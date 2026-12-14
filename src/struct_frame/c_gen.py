#!/usr/bin/env python3
# kate: replace-tabs on; indent-width 4;
"""
C code generator for struct-frame.

This module generates C code for struct serialization with manual Pack/Unpack
functions for binary compatibility across platforms.
"""

from struct_frame import version, NamingStyleC, camel_to_snake_case, pascal_case, build_enum_leading_comments, build_enum_values, get_discriminator_enum_name, build_discriminator_enum_values
from struct_frame.base import (c_copy_test_text, format_file_docs, length_clamp_needed,
                               message_type_dependencies, type_header_include)
from struct_frame import literals as _lit

_style_c = NamingStyleC()

c_types = {"uint8": "uint8_t",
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
           "string": "char",  # Add string type support
           "bytes": "char",   # bytes treated identically to string (same wire format)
           }


def _c_byte_array_literal(data):
    """Render `data` as a C brace-initializer list body, e.g. "0x01, 0x02"."""
    return ', '.join('0x%02x' % b for b in data)


def _c_scalar_default_literal(field):
    """Render field.default as a C literal for a direct assignment."""
    if field.field_type == "bool":
        return "true" if field.default else "false"
    if field.field_type == "float":
        return f"{field.default}f"
    if field.field_type == "double":
        return f"{field.default}"
    return f"{field.default}"


def _c_struct_has_defaults(msg):
    return msg is not None and getattr(msg, 'default_bytes', b"") not in (b"", b"\x00" * msg.size)


def _c_struct_type(msg):
    return '%s%s' % (pascal_case(msg.package), msg.name)


def _c_is_struct_field(field):
    return not field.is_default_type and not field.is_enum and field.type_ref is not None


def _c_element_stmts(field, value, lhs, fresh):
    """Statements giving the lvalue *lhs* (one element of *field*) the canonical *value*.

    *fresh* means lhs is still all zero; otherwise (an override inside a struct that was
    initialized to its own defaults) strings are cleared first so no stale bytes remain.
    """
    if field.is_enum:
        return [f'{lhs} = {field.type_ref.data[value][0]}; /* {field.field_type}.{value} */']
    if field.field_type in ("string", "bytes"):
        data = value if isinstance(value, (bytes, bytearray)) else value.encode('utf-8')
        stmts = []
        target = lhs if (field.is_array or field.size_option is not None) else f'{lhs}.data'
        if not fresh:
            stmts.append(f'memset(&{lhs}, 0, sizeof({lhs}));')
        if not (field.is_array or field.size_option is not None) and data:
            stmts.append(f'{lhs}.length = {len(data)};')
        if data:
            stmts.append(f'memcpy({target}, (const uint8_t[]){{{_c_byte_array_literal(data)}}}, {len(data)});')
        return stmts
    if field.is_default_type:
        return [f'{lhs} = {_lit.c_scalar(field.field_type, value)};']
    # A struct value: the struct's own defaults, then the fields the value sets.
    stmts = []
    if fresh and _c_struct_has_defaults(field.type_ref):
        stmts.append(f'{_c_struct_type(field.type_ref)}_init(&{lhs});')
    for name, sub_value in value.items():
        sub_field = field.type_ref.fields[name]
        sub_fresh = fresh and not _c_struct_has_defaults(field.type_ref)
        stmts.extend(_c_value_stmts(sub_field, sub_value, f'{lhs}.{name}', sub_fresh))
    return stmts


def _c_value_stmts(field, value, lhs, fresh):
    """Statements giving the lvalue *lhs* of *field*'s type the canonical *value*."""
    if not field.is_array:
        return _c_element_stmts(field, value, lhs, fresh)
    stmts = []
    if not fresh:
        stmts.append(f'memset(&{lhs}, 0, sizeof({lhs}));')
    bounded = field.size_option is None
    data = f'{lhs}.data' if bounded else lhs
    capacity = field.max_size if bounded else field.size_option
    struct_slots = _c_is_struct_field(field) and _c_struct_has_defaults(field.type_ref)
    if struct_slots:
        # Every slot starts at the element struct's defaults.
        stmts.append(f'for (size_t i_ = 0; i_ < {capacity}; i_++) '
                     f'{_c_struct_type(field.type_ref)}_init(&{data}[i_]);')
    if bounded and value:
        stmts.append(f'{lhs}.count = {len(value)};')
    for index, item in enumerate(value):
        stmts.extend(_c_element_stmts(field, item, f'{data}[{index}]', fresh=not struct_slots))
    return stmts


def _c_field_default_stmts(field):
    """Generate the C statement(s) that apply field's schema default onto an
    already-zeroed `msg`, for use inside <StructName>_init(). Returns a list
    of statement strings (no trailing newline), or [] if nothing to do (the
    zero from the preceding memset is already correct).

    A raw byte-blob memcpy isn't safe here: not-fully-variable packages use
    #pragma pack(1) (struct layout == wire layout) but all-variable packages
    don't (see FileCGen.generate's `packed_structs`), so this assigns each
    defaulted field individually -- correct regardless of struct packing.
    """
    lhs = f'msg->{field.name}'
    if field.default is not None:
        return _c_value_stmts(field, field.default, lhs, fresh=True)
    if field.is_array:
        # No default, but slots of a struct type with defaults start at those defaults.
        return _c_value_stmts(field, [], lhs, fresh=True)
    if _c_is_struct_field(field) and _c_struct_has_defaults(field.type_ref):
        # Nested message field with no default of its own, but its type has defaults
        # somewhere inside it -- recurse so they still apply.
        return [f'{_c_struct_type(field.type_ref)}_init(&{lhs});']
    return []


class EnumCGen():
    @staticmethod
    def generate(field):
        result = build_enum_leading_comments(field.comments)

        enum_name = '%s%s' % (pascal_case(field.package), field.name)
        result += 'typedef enum %s {\n' % (enum_name)

        # C uses ENUM_NAME_VALUE format with prefix
        enum_prefix = camel_to_snake_case(field.name).upper()
        
        def c_value_generator(name, entry_name, value, comma):
            return "    %s_%s = %d%s" % (enum_prefix, entry_name, value, comma)

        enum_values = build_enum_values(
            field, _style_c,
            skip_trailing_comma=True,
            value_generator=c_value_generator
        )

        result += '\n'.join(enum_values)
        result += '\n} %s;\n' % (enum_name)

        result += 'typedef uint8_t %s_t;' % (enum_name)

        # Add module-prefixed enum constants for compatibility
        result += '\n\n/* Enum constants with module prefix */\n'
        module_prefix = camel_to_snake_case(field.package).upper()
        for d in field.data:
            # Use the already correct enum constant name
            enum_constant = f"{enum_prefix}_{_style_c.enum_entry(d)}"
            module_constant = f"{module_prefix}_{enum_constant}"
            result += f'#define {module_constant:<35} {enum_constant}\n'

        # Add enum-to-string helper function
        result += f'\n\n/* Convert {enum_name} to string */\n'
        result += f'static inline const char* {enum_name}_to_string({enum_name} value) {{\n'
        result += '    switch (value) {\n'
        for d in field.data:
            enum_constant = f"{enum_prefix}_{_style_c.enum_entry(d)}"
            result += f'        case {enum_constant}: return "{_style_c.enum_entry(d)}";\n'
        result += '        default: return "UNKNOWN";\n'
        result += '    }\n'
        result += '}\n'

        return result

    @staticmethod
    def generate_nested_for_c(enum, msg_name):
        """Generate a flattened C enum for a message-nested enum (C has no nested types).
        
        The enum is named MsgNameEnumName and values are MSGNAME_ENUMNAME_VALUE.
        """
        result = ''
        if enum.comments:
            result += build_enum_leading_comments(enum.comments)
        enum_name = f'{msg_name}{enum.name}'
        enum_prefix = f'{camel_to_snake_case(msg_name).upper()}_{camel_to_snake_case(enum.name).upper()}'
        result += f'/* Nested enum {msg_name}::{enum.name} (flattened for C) */\n'
        result += f'typedef enum {enum_name} {{\n'
        entries = list(enum.data.items())
        for i, (entry_name, (value, comments)) in enumerate(entries):
            for c in comments:
                result += f'    {c}\n'
            comma = ',' if i < len(entries) - 1 else ''
            result += f'    {enum_prefix}_{_style_c.enum_entry(entry_name)} = {value}{comma}\n'
        result += f'}} {enum_name};\n'
        result += f'typedef uint8_t {enum_name}_t;\n'
        # enum-to-string helper
        result += f'\n/* Convert {enum_name} to string */\n'
        result += f'static inline const char* {enum_name}_to_string({enum_name} value) {{\n'
        result += '    switch (value) {\n'
        for entry_name, (value, _) in enum.data.items():
            result += f'        case {enum_prefix}_{_style_c.enum_entry(entry_name)}: return "{_style_c.enum_entry(entry_name)}";\n'
        result += '        default: return "UNKNOWN";\n'
        result += '    }\n'
        result += '}\n'
        return result


class FieldCGen():
    @staticmethod
    def generate(field):
        result = ''
        var_name = field.name
        type_name = field.field_type

        # Handle basic type resolution
        if type_name in c_types:
            base_type = c_types[type_name]
        else:
            if getattr(field, 'type_message', None):
                # Nested enum: flattened as PackageMsgNameEnumName_t
                pkg_prefix = pascal_case(field.type_package if field.type_package else field.package)
                base_type = f'{pkg_prefix}{field.type_message}{type_name}_t'
            else:
                pkg_prefix = field.type_package if field.type_package else field.package
                if field.is_enum:
                    base_type = '%s%s_t' % (pascal_case(pkg_prefix), type_name)
                else:
                    base_type = '%s%s' % (pascal_case(pkg_prefix), type_name)

        # Handle arrays
        if field.is_array:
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

            result += f"    {declaration}{comment}"

        # Handle regular strings
        elif field.field_type in ("string", "bytes"):
            if field.size_option is not None:
                # Fixed string: exactly size_option characters
                declaration = f"char {var_name}[{field.size_option}];"
                comment = f"  // Fixed string: exactly {field.size_option} chars"
            elif field.max_size is not None:
                # Variable string: length (uint8_t or uint16_t) + max characters
                length_type = "uint16_t" if field.max_size > 255 else "uint8_t"
                declaration = f"struct {{ {length_type} length; char data[{field.max_size}]; }} {var_name};"
                comment = f"  // Variable string: up to {field.max_size} chars"
            else:
                declaration = f"char {var_name}[1];"  # Fallback
                comment = "  // String (error in size specification)"

            result += f"    {declaration}{comment}"

        # Handle regular fields
        else:
            result += f"    {base_type} {var_name};"

        # Add leading comments
        leading_comment = field.comments
        if leading_comment:
            result = "".join(c + "\n" for c in leading_comment) + result

        return result



class OneOfCGen():
    @staticmethod
    def generate_discriminator_enum(oneof, msg_name, package=None):
        """Generate a discriminator enum for field_order oneofs in C."""
        if not oneof.auto_discriminator or oneof.discriminator_type != "field_order":
            return ''

        enum_name = get_discriminator_enum_name(oneof, msg_name)
        prefix = f'{camel_to_snake_case(msg_name).upper()}_{camel_to_snake_case(oneof.name).upper()}_FIELD'

        def none_entry():
            return f'    {prefix}_NONE = 0,'

        def field_entry(field_name, field_order, is_last):
            value = f'{prefix}_{camel_to_snake_case(field_name).upper()}'
            return f'    {value} = {field_order},'

        lines = build_discriminator_enum_values(oneof, none_entry, field_entry)
        result = f'/* Discriminator enum for {msg_name}::{oneof.name} oneof */\n'
        result += f'typedef enum {enum_name} {{\n'
        result += '\n'.join(lines) + '\n'
        result += f'}} {enum_name};\n'
        # uint8_t typedef so #pragma pack(1) keeps the struct field at 1 byte
        # (plain C enum is int-sized and cannot be shrunk by pack).
        result += f'typedef uint8_t {enum_name}_t;\n\n'
        return result

    @staticmethod
    def get_discriminator_enum_name(oneof, msg_name):
        """Get the enum type name for a field_order discriminator."""
        return get_discriminator_enum_name(oneof, msg_name)
    
    @staticmethod
    def generate(oneof, package=None, msg_name=None):
        """Generate C union for a oneof construct."""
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
                # Use the uint8_t typedef so #pragma pack(1) keeps the field at 1 byte
                enum_name = OneOfCGen.get_discriminator_enum_name(oneof, msg_name) if msg_name else 'uint8_t'
                result += f'    {enum_name}_t {oneof.name}_discriminator;  // Auto-generated field order discriminator\n'
        
        # Generate the union
        result += f'    union {{\n'
        
        # Generate each field in the union
        for key, field in oneof.fields.items():
            field_code = FieldCGen.generate(field)
            # Indent the field code properly (remove leading spaces and add union indent)
            field_code = field_code.strip()
            result += f'        {field_code}\n'
        
        # Pad union to oneof.size if min_size_override or max_size_override inflated it
        # beyond the largest variant. Keeps sizeof(union) == oneof.size so the struct
        # memory layout matches the wire layout (needed for the fast memcpy path).
        _max_variant = max((fs for _, _, fs in oneof.variant_info), default=0)
        if oneof.size > _max_variant:
            result += f'        uint8_t _padding[{oneof.size}];  /* pad union to oneof.size */\n'
        
        result += f'    }} {oneof.name};'
        
        return result


class MessageCGen():
    @staticmethod
    def _generate_field_comparison(field):
        """Generate comparison code for a single field in C."""
        var_name = field.name
        type_name = field.field_type
        
        # Handle arrays
        if field.is_array:
            if field.field_type in ("string", "bytes"):
                if field.size_option is not None:
                    # Fixed string array: memcmp
                    return f'(memcmp(a->{var_name}, b->{var_name}, sizeof(a->{var_name})) == 0)'
                elif field.max_size is not None:
                    # Variable string array: compare count and data
                    return f'(a->{var_name}.count == b->{var_name}.count && memcmp(a->{var_name}.data, b->{var_name}.data, sizeof(a->{var_name}.data)) == 0)'
                else:
                    return f'(memcmp(a->{var_name}, b->{var_name}, sizeof(a->{var_name})) == 0)'
            else:
                # Non-string arrays
                if field.size_option is not None:
                    # Fixed array: memcmp
                    return f'(memcmp(a->{var_name}, b->{var_name}, sizeof(a->{var_name})) == 0)'
                elif field.max_size is not None:
                    # Variable array: compare count and data
                    return f'(a->{var_name}.count == b->{var_name}.count && memcmp(a->{var_name}.data, b->{var_name}.data, sizeof(a->{var_name}.data)) == 0)'
                else:
                    return f'(memcmp(a->{var_name}, b->{var_name}, sizeof(a->{var_name})) == 0)'
        
        # Handle regular strings
        elif field.field_type in ("string", "bytes"):
            if field.size_option is not None:
                # Fixed string: strncmp
                return f'(strncmp(a->{var_name}, b->{var_name}, {field.size_option}) == 0)'
            elif field.max_size is not None:
                # Variable string: compare length and data
                return f'(a->{var_name}.length == b->{var_name}.length && strncmp(a->{var_name}.data, b->{var_name}.data, {field.max_size}) == 0)'
            else:
                return f'(strcmp(a->{var_name}, b->{var_name}) == 0)'
        
        # Handle nested structs and enums with memcmp
        elif type_name not in c_types:
            return f'(memcmp(&a->{var_name}, &b->{var_name}, sizeof(a->{var_name})) == 0)'
        
        # Handle regular fields (primitives)
        else:
            return f'(a->{var_name} == b->{var_name})'
    
    @staticmethod
    def _generate_oneof_comparison(oneof):
        """Generate comparison code for a oneof (union) in C."""
        comparisons = []
        
        # If auto-discriminator is enabled, compare discriminator first
        if oneof.auto_discriminator:
            comparisons.append(f'(a->{oneof.name}_discriminator == b->{oneof.name}_discriminator)')
        
        # Compare the union as raw bytes (since we don't know which variant is active)
        comparisons.append(f'(memcmp(&a->{oneof.name}, &b->{oneof.name}, sizeof(a->{oneof.name})) == 0)')
        
        return ' && '.join(comparisons)
    
    @staticmethod
    def generate(msg, package=None, equality=False, packed_structs=True):
        leading_comment = msg.comments

        result = ''
        if leading_comment:
            for c in msg.comments:
                result += '%s\n' % c

        structName = '%s%s' % (pascal_case(msg.package), msg.name)
        result += 'typedef struct %s {' % structName

        result += '\n'

        size = 1
        if not msg.fields and not msg.oneofs:
            # Empty structs are not allowed in C standard.
            # Therefore add a dummy field if an empty message occurs.
            result += '    char dummy_field;'
        else:
            size = msg.size

        # Generate regular fields
        result += '\n'.join([FieldCGen.generate(f)
                            for key, f in msg.fields.items()])
        
        # Generate oneofs
        if msg.oneofs:
            if msg.fields:
                result += '\n'
            result += '\n'.join([OneOfCGen.generate(o, package, structName)
                                for key, o in msg.oneofs.items()])
        
        result += '\n}'
        result += ' %s;\n\n' % structName

        defineName = '%s_%s' % (camel_to_snake_case(
            msg.package).upper(), camel_to_snake_case(msg.name).upper())
        result += '#define %s_MAX_SIZE %d\n' % (defineName, size)
        # Wire-evolution: BASE_SIZE is the size of the non-extension portion.
        # Equal to MAX_SIZE for messages without `option extensions_start = N;`.
        result += '#define %s_BASE_SIZE %d\n' % (defineName, msg.base_size)
        
        # Add MIN_SIZE for variable messages
        if msg.variable:
            result += '#define %s_MIN_SIZE %d\n' % (defineName, msg.min_size)
            result += '#define %s_IS_VARIABLE 1\n' % defineName

        if msg.id is not None:
            # When package has a package ID, generate 16-bit message ID as (pkg_id << 8) | msg_id
            if package and package.package_id is not None:
                # Compute combined 16-bit message ID
                combined_msg_id = (package.package_id << 8) | msg.id
                result += '#define %s_MSG_ID %d\n' % (defineName, combined_msg_id)
            else:
                # No package ID, use plain message ID
                result += '#define %s_MSG_ID %d\n' % (defineName, msg.id)
        
        # Add magic numbers for checksum
        if msg.id is not None and msg.magic_bytes:
            result += f'#define {defineName}_MAGIC1 {msg.magic_bytes[0]} /* Checksum magic (based on field types and positions) */\n'
            result += f'#define {defineName}_MAGIC2 {msg.magic_bytes[1]} /* Checksum magic (based on field types and positions) */\n'

        # Default-value initialization helper. C structs can't have default
        # member initializers, so this is the generated substitute: it's also
        # reused as the zero/default fill step in deserialize() below, so a
        # truncated buffer's missing trailing bytes resolve to the schema
        # default instead of always zero (wire evolution). Zero first, then
        # assign only the fields that declare a [default=...] (or, for a
        # nested-message field with none of its own, recurse into that
        # type's _init() so its internal defaults still apply) -- assigning
        # field-by-field rather than memcpy-ing a precomputed wire-byte blob
        # keeps this correct regardless of whether this package's structs
        # are #pragma pack(1)'d (see `packed_structs` above: an all-variable
        # package skips packing, so struct layout can differ from wire layout).
        default_stmts = []
        for f in msg.fields.values():
            default_stmts.extend(_c_field_default_stmts(f))
        result += f'/**\n'
        result += f' * Initialize *msg with its schema default values ([default = ...] in the\n'
        result += f' * .sf source; zero for fields without one).\n'
        result += f' */\n'
        result += f'static inline void {structName}_init({structName}* msg) {{\n'
        result += f'    memset(msg, 0, sizeof(*msg));\n'
        for stmt in default_stmts:
            result += f'    {stmt}\n'
        result += f'}}\n\n'

        # Generate variable message functions
        if msg.variable:
            result += MessageCGen._generate_variable_functions(msg, structName, defineName, packed_structs)
        
        # Generate unified unpack() for messages with MSG_ID (both variable and non-variable)
        if msg.id is not None:
            result += MessageCGen._generate_unified_unpack(msg, structName, defineName)
            result += MessageCGen._generate_default_helpers(msg, structName, defineName)

        # Generate equality function if requested
        if equality:
            func_name = f'{structName}_equals'
            result += f'\nstatic inline bool {func_name}(const {structName}* a, const {structName}* b) {{\n'
            
            comparisons = []
            
            # Handle empty structs
            if not msg.fields and not msg.oneofs:
                comparisons.append('(a->dummy_field == b->dummy_field)')
            else:
                # Generate field comparisons
                for key, field in msg.fields.items():
                    comparisons.append(MessageCGen._generate_field_comparison(field))
                
                # Generate oneof comparisons
                for key, oneof in msg.oneofs.items():
                    comparisons.append(MessageCGen._generate_oneof_comparison(oneof))
            
            if comparisons:
                result += '    return ' + ' &&\n           '.join(comparisons) + ';\n'
            else:
                result += '    return true;\n'
            
            result += '}\n'

        return result + '\n'
    
    @staticmethod
    def _generate_default_helpers(msg, structName, defineName):
        """<S>_reset / <S>_is_default / <S>_<field>_is_default (compared by encoding)."""
        S = structName
        buf = f'{defineName}_MAX_SIZE + 1'
        r = f'\n/** Reset *msg to its schema defaults (the same as {S}_init). */\n'
        r += f'static inline void {S}_reset({S}* msg) {{ {S}_init(msg); }}\n'
        r += '\n/* True when a and b encode to the same bytes. */\n'
        r += f'static inline bool {S}_same_encoding_(const {S}* a, const {S}* b) {{\n'
        r += f'    uint8_t x[{buf}], y[{buf}];\n'
        r += f'    size_t nx = {S}_serialize(a, x), ny = {S}_serialize(b, y);\n'
        r += '    return nx == ny && memcmp(x, y, nx) == 0;\n'
        r += '}\n'
        r += '\n/** True when *msg encodes exactly like a message at its schema defaults. */\n'
        r += f'static inline bool {S}_is_default(const {S}* msg) {{\n'
        r += f'    {S} d;\n    {S}_init(&d);\n'
        r += f'    return {S}_same_encoding_(msg, &d);\n'
        r += '}\n'
        for name in msg.fields:
            r += f'\n/** True when field {name} of *msg holds its schema default. */\n'
            r += f'static inline bool {S}_{name}_is_default(const {S}* msg) {{\n'
            r += f'    {S} d, probe;\n    {S}_init(&d);\n    {S}_init(&probe);\n'
            r += f'    memcpy(&probe.{name}, &msg->{name}, sizeof(probe.{name}));\n'
            r += f'    return {S}_same_encoding_(&probe, &d);\n'
            r += '}\n'
        return r

    @staticmethod
    def _generate_variable_functions(msg, structName, defineName, packed_structs=True):
        """Generate serialized_size and serialize (variable) functions for variable messages."""
        result = ''
        
        # Generate serialized_size function - calculates actual size based on current data
        result += f'\n/**\n'
        result += f' * Calculate the serialized size of a {structName} message.\n'
        result += f' * @param msg Pointer to the message\n'
        result += f' * @return The size in bytes when serialized (variable, between MIN_SIZE and MAX_SIZE)\n'
        result += f' */\n'
        result += f'static inline size_t {structName}_serialized_size(const {structName}* msg) {{\n'
        result += f'    size_t size = 0;\n'
        
        type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4,
                      "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
        for key, field in msg.fields.items():
            var_name = field.name
            if field.is_array and field.max_size is not None:
                # Variable array: count field (1 or 2 bytes) + actual data
                count_bytes = 2 if field.max_size > 255 else 1
                # Clamp to max_size so this stays in lockstep with _serialize_variable,
                # which never emits more than max_size elements.
                clamped = (f'(size_t)(msg->{var_name}.count > {field.max_size} ? {field.max_size} : msg->{var_name}.count)'
                           if length_clamp_needed(field.max_size) else f'(size_t)msg->{var_name}.count')
                if field.field_type in ("string", "bytes"):
                    element_size = field.element_size if field.element_size else 1
                    result += f'    size += {count_bytes} + {clamped} * {element_size};  // {var_name}: count + data\n'
                else:
                    if field.field_type in type_sizes:
                        element_size = type_sizes[field.field_type]
                    else:
                        # Nested message: derive element size from total field size minus count field
                        element_size = (field.size - count_bytes) // field.max_size
                    result += f'    size += {count_bytes} + {clamped} * {element_size};  // {var_name}: count + data\n'
            elif field.field_type in ("string", "bytes") and field.max_size is not None:
                # Variable string: length field (1 or 2 bytes) + actual data
                length_bytes = 2 if field.max_size > 255 else 1
                clamped = (f'(size_t)(msg->{var_name}.length > {field.max_size} ? {field.max_size} : msg->{var_name}.length)'
                           if length_clamp_needed(field.max_size) else f'(size_t)msg->{var_name}.length')
                result += f'    size += {length_bytes} + {clamped};  // {var_name}: length + data\n'
            else:
                # Fixed-size field
                result += f'    size += {field.size};  // {var_name}\n'
        
        # Oneofs: discriminator + union payload (or length-prefix + variant size for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                result += f'    size += {disc_bytes};  // {oneof_name} discriminator\n'
            if oneof.variable:
                result += f'    size += 2;  // {oneof_name} variable-length prefix\n'
                result += f'    {{\n'
                result += f'        uint16_t _{oneof_name}_vlen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'        if (msg->{oneof_name}_discriminator == {disc_val}) _{oneof_name}_vlen = {field_size};  // {field_name}\n'
                if oneof.min_size_override:
                    result += f'        if (_{oneof_name}_vlen < {oneof.min_size_override}) _{oneof_name}_vlen = {oneof.min_size_override};\n'
                result += f'        size += _{oneof_name}_vlen;\n'
                result += f'    }}\n'
            elif oneof.discriminator_type is not None:
                result += f'    {{\n'
                result += f'        uint16_t _{oneof_name}_tlen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'        if (msg->{oneof_name}_discriminator == {disc_val}) _{oneof_name}_tlen = {field_size};  // {field_name}\n'
                if oneof.min_size_override:
                    result += f'        if (_{oneof_name}_tlen < {oneof.min_size_override}) _{oneof_name}_tlen = {oneof.min_size_override};\n'
                result += f'        size += _{oneof_name}_tlen;  // {oneof_name} trimmed union payload\n'
                result += f'    }}\n'
            else:
                result += f'    size += {oneof.size};  // {oneof_name} union payload\n'
        
        result += f'    return size;\n'
        result += f'}}\n'
        
        # Generate _serialize_variable function - serializes only used bytes (internal function)
        result += f'\n/**\n'
        result += f' * Serialize a {structName} message into a buffer using variable-length encoding.\n'
        result += f' * Only serializes the actual used bytes, not the full MAX_SIZE.\n'
        result += f' * @param msg Pointer to the message to serialize\n'
        result += f' * @param buffer Output buffer (must be at least {structName}_serialized_size(msg) bytes)\n'
        result += f' * @return The number of bytes written\n'
        result += f' */\n'
        result += f'static inline size_t {structName}_serialize_variable(const {structName}* msg, uint8_t* buffer) {{\n'
        result += f'    size_t offset = 0;\n'
        
        _type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4,
                       "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}

        # Coalesce runs of fixed-size fields only when struct packing is enabled.
        # Without packing, padding can appear between fields and run memcpy would
        # no longer match wire layout.
        _run_start = [None]   # name of first field in the current fixed run
        _run_size = [0]

        def _flush_fixed_run():
            if _run_start[0] is None:
                return
            nonlocal result
            result += f'    // fixed run ({_run_size[0]} bytes)\n'
            result += f'    memcpy(buffer + offset, &msg->{_run_start[0]}, {_run_size[0]}); offset += {_run_size[0]};\n'
            _run_start[0] = None
            _run_size[0] = 0

        for key, field in msg.fields.items():
            var_name = field.name
            if field.is_array and field.max_size is not None:
                if packed_structs:
                    _flush_fixed_run()
                # Variable array: count is stored as uint8_t or uint16_t in the struct
                count_bytes = 2 if field.max_size > 255 else 1
                if field.field_type in ("string", "bytes"):
                    element_size = field.element_size if field.element_size else 1
                    label = 'variable string array'
                else:
                    if field.field_type in _type_sizes:
                        element_size = _type_sizes[field.field_type]
                    else:
                        element_size = (field.size - count_bytes) // field.max_size
                    label = 'variable array'
                # .data is a fixed max_size array: copying .count elements unchecked
                # reads past it when the caller left an inconsistent count behind.
                result += f'    // {var_name}: {label}\n'
                result += f'    {{\n'
                _n_expr = (f'msg->{var_name}.count > {field.max_size} ? {field.max_size} : msg->{var_name}.count'
                           if length_clamp_needed(field.max_size) else f'msg->{var_name}.count')
                result += f'        size_t _n = {_n_expr};\n'
                if count_bytes == 2:
                    result += f'        uint16_t _n16 = (uint16_t)_n;\n'
                    result += f'        memcpy(buffer + offset, &_n16, 2); offset += 2;\n'
                else:
                    result += f'        buffer[offset++] = (uint8_t)_n;\n'
                result += f'        memcpy(buffer + offset, msg->{var_name}.data, _n * {element_size});\n'
                result += f'        offset += _n * {element_size};\n'
                result += f'    }}\n'
            elif field.field_type in ("string", "bytes") and field.max_size is not None:
                if packed_structs:
                    _flush_fixed_run()
                # Variable string: length stored as uint8_t or uint16_t in the struct
                length_bytes = 2 if field.max_size > 255 else 1
                result += f'    // {var_name}: variable string\n'
                result += f'    {{\n'
                _n_expr = (f'msg->{var_name}.length > {field.max_size} ? {field.max_size} : msg->{var_name}.length'
                           if length_clamp_needed(field.max_size) else f'msg->{var_name}.length')
                result += f'        size_t _n = {_n_expr};\n'
                if length_bytes == 2:
                    result += f'        uint16_t _n16 = (uint16_t)_n;\n'
                    result += f'        memcpy(buffer + offset, &_n16, 2); offset += 2;\n'
                else:
                    result += f'        buffer[offset++] = (uint8_t)_n;\n'
                result += f'        memcpy(buffer + offset, msg->{var_name}.data, _n);\n'
                result += f'        offset += _n;\n'
                result += f'    }}\n'
            else:
                if packed_structs:
                    # Fixed-size field - accumulate into the current contiguous run
                    if _run_start[0] is None:
                        _run_start[0] = var_name
                    _run_size[0] += field.size
                else:
                    # Without packing, serialize each field independently to avoid padding bytes.
                    result += f'    memcpy(buffer + offset, &msg->{var_name}, {field.size}); offset += {field.size};\n'

        # Flush any trailing fixed run before the oneofs
        if packed_structs:
            _flush_fixed_run()

        # Oneofs: write discriminator then union bytes (or length-prefix + variant bytes for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'    // {oneof_name} discriminator (uint16)\n'
                    result += f'    memcpy(buffer + offset, &msg->{oneof_name}_discriminator, 2);\n'
                    result += f'    offset += 2;\n'
                else:  # field_order (uint8)
                    result += f'    // {oneof_name} discriminator (uint8)\n'
                    result += f'    buffer[offset++] = (uint8_t)msg->{oneof_name}_discriminator;\n'
            if oneof.variable:
                result += f'    // {oneof_name} variable-length union: write uint16 length + variant bytes\n'
                result += f'    {{\n'
                result += f'        uint16_t _{oneof_name}_len = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'        if (msg->{oneof_name}_discriminator == {disc_val}) _{oneof_name}_len = {field_size};\n'
                if oneof.min_size_override:
                    result += f'        if (_{oneof_name}_len < {oneof.min_size_override}) _{oneof_name}_len = {oneof.min_size_override};\n'
                result += f'        memcpy(buffer + offset, &_{oneof_name}_len, 2);\n'
                result += f'        offset += 2;\n'
                result += f'        if (_{oneof_name}_len > 0) {{\n'
                result += f'            memcpy(buffer + offset, &msg->{oneof_name}, _{oneof_name}_len);\n'
                result += f'            offset += _{oneof_name}_len;\n'
                result += f'        }}\n'
                result += f'    }}\n'
            elif oneof.discriminator_type is not None:
                _trim_label = f'trimmed union (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union'
                result += f'    // {oneof_name}: {_trim_label}\n'
                result += f'    {{\n'
                result += f'        uint16_t _{oneof_name}_tlen = 0;\n'
                result += f'        uint16_t _{oneof_name}_vlen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'        if (msg->{oneof_name}_discriminator == {disc_val}) {{ _{oneof_name}_tlen = {field_size}; _{oneof_name}_vlen = {field_size}; }}\n'
                if oneof.min_size_override:
                    result += f'        if (_{oneof_name}_tlen < {oneof.min_size_override}) _{oneof_name}_tlen = {oneof.min_size_override};\n'
                result += f'        memcpy(buffer + offset, &msg->{oneof_name}, _{oneof_name}_vlen);\n'
                result += f'        if (_{oneof_name}_tlen > _{oneof_name}_vlen) memset(buffer + offset + _{oneof_name}_vlen, 0, (size_t)(_{oneof_name}_tlen - _{oneof_name}_vlen));  /* zero min_size padding */\n'
                result += f'        offset += _{oneof_name}_tlen;\n'
                result += f'    }}\n'
            else:
                result += f'    // {oneof_name} union payload ({oneof.size} bytes)\n'
                result += f'    memcpy(buffer + offset, &msg->{oneof_name}, {oneof.size});\n'
                result += f'    offset += {oneof.size};\n'
        
        result += f'    return offset;\n'
        result += f'}}\n'
        
        # Generate _deserialize_variable function - deserializes variable-length data (internal function)
        result += f'\n/**\n'
        result += f' * Deserialize a {structName} message from a buffer with variable-length encoding.\n'
        result += f' * @param buffer Input buffer\n'
        result += f' * @param buffer_size Size of the input buffer\n'
        result += f' * @param msg Pointer to the message to deserialize into\n'
        result += f' * @return The number of bytes read, or 0 if buffer is too small\n'
        result += f' */\n'
        result += f'static inline size_t {structName}_deserialize_variable(const uint8_t* buffer, size_t buffer_size, {structName}* msg) {{\n'
        result += f'    size_t offset = 0;\n'
        result += f'    {structName}_init(msg);  // Schema defaults, or zero if none\n'
        
        _type_sizes2 = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4,
                        "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
        for key, field in msg.fields.items():
            var_name = field.name
            field_lines = []
            min_prefix = 0
            if field.is_array and field.max_size is not None:
                # Variable array: count stored as uint8_t or uint16_t on the wire
                count_bytes = 2 if field.max_size > 255 else 1
                min_prefix = count_bytes
                if field.field_type in ("string", "bytes"):
                    element_size = field.element_size if field.element_size else 1
                    field_lines.append(f'// {var_name}: variable string array')
                    if count_bytes == 2:
                        field_lines.append(f'if (offset + 2 > buffer_size) return 0;')
                        field_lines.append(f'memcpy(&msg->{var_name}.count, buffer + offset, 2); offset += 2;')
                        if length_clamp_needed(field.max_size):
                            field_lines.append(f'if (msg->{var_name}.count > {field.max_size}) return 0;')
                    else:
                        field_lines.append(f'if (offset >= buffer_size) return 0;')
                        field_lines.append(f'msg->{var_name}.count = buffer[offset++];')
                        if length_clamp_needed(field.max_size):
                            field_lines.append(f'if (msg->{var_name}.count > {field.max_size}) return 0;')
                    field_lines.append(f'if (offset + msg->{var_name}.count * {element_size} > buffer_size) return 0;')
                    field_lines.append(f'memcpy(msg->{var_name}.data, buffer + offset, msg->{var_name}.count * {element_size});')
                    field_lines.append(f'offset += msg->{var_name}.count * {element_size};')
                else:
                    if field.field_type in _type_sizes2:
                        element_size = _type_sizes2[field.field_type]
                    else:
                        element_size = (field.size - count_bytes) // field.max_size
                    field_lines.append(f'// {var_name}: variable array')
                    if count_bytes == 2:
                        field_lines.append(f'if (offset + 2 > buffer_size) return 0;')
                        field_lines.append(f'memcpy(&msg->{var_name}.count, buffer + offset, 2); offset += 2;')
                        if length_clamp_needed(field.max_size):
                            field_lines.append(f'if (msg->{var_name}.count > {field.max_size}) return 0;')
                    else:
                        field_lines.append(f'if (offset >= buffer_size) return 0;')
                        field_lines.append(f'msg->{var_name}.count = buffer[offset++];')
                        if length_clamp_needed(field.max_size):
                            field_lines.append(f'if (msg->{var_name}.count > {field.max_size}) return 0;')
                    field_lines.append(f'if (offset + msg->{var_name}.count * {element_size} > buffer_size) return 0;')
                    field_lines.append(f'memcpy(msg->{var_name}.data, buffer + offset, msg->{var_name}.count * {element_size});')
                    field_lines.append(f'offset += msg->{var_name}.count * {element_size};')
            elif field.field_type in ("string", "bytes") and field.max_size is not None:
                # Variable string: length stored as uint8_t or uint16_t on the wire
                length_bytes = 2 if field.max_size > 255 else 1
                min_prefix = length_bytes
                field_lines.append(f'// {var_name}: variable string')
                if length_bytes == 2:
                    field_lines.append(f'if (offset + 2 > buffer_size) return 0;')
                    field_lines.append(f'memcpy(&msg->{var_name}.length, buffer + offset, 2); offset += 2;')
                    if length_clamp_needed(field.max_size):
                        field_lines.append(f'if (msg->{var_name}.length > {field.max_size}) return 0;')
                else:
                    field_lines.append(f'if (offset >= buffer_size) return 0;')
                    field_lines.append(f'msg->{var_name}.length = buffer[offset++];')
                    if length_clamp_needed(field.max_size):
                        field_lines.append(f'if (msg->{var_name}.length > {field.max_size}) return 0;')
                field_lines.append(f'if (offset + msg->{var_name}.length > buffer_size) return 0;')
                field_lines.append(f'memcpy(msg->{var_name}.data, buffer + offset, msg->{var_name}.length);')
                field_lines.append(f'offset += msg->{var_name}.length;')
            else:
                # Fixed-size field
                min_prefix = field.size
                field_lines.append(f'// {var_name}: fixed size ({field.size} bytes)')
                field_lines.append(f'if (offset + {field.size} > buffer_size) return 0;')
                field_lines.append(f'memcpy(&msg->{var_name}, buffer + offset, {field.size});')
                field_lines.append(f'offset += {field.size};')

            if getattr(field, 'is_extension', False):
                # Extension field: older senders may omit it entirely. Only attempt
                # the read if enough bytes remain; otherwise leave the field at its
                # zero-initialized default (wire evolution, no caller padding needed).
                result += f'    // {var_name}: extension field, tolerate a short buffer\n'
                result += f'    if (offset + {min_prefix} <= buffer_size) {{\n'
                for line in field_lines:
                    result += f'    {line}\n'
                result += f'    }}\n'
            else:
                for line in field_lines:
                    result += f'    {line}\n'
        
        # Oneofs: read discriminator then union bytes (or length-prefix + variant bytes for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'    // {oneof_name} discriminator (uint16)\n'
                    result += f'    if (offset + 2 > buffer_size) return 0;\n'
                    result += f'    memcpy(&msg->{oneof_name}_discriminator, buffer + offset, 2);\n'
                    result += f'    offset += 2;\n'
                else:  # field_order (uint8_t typedef)
                    result += f'    // {oneof_name} discriminator (uint8)\n'
                    result += f'    if (offset >= buffer_size) return 0;\n'
                    disc_enum = f'{structName}{pascal_case(oneof_name)}Field'
                    result += f'    msg->{oneof_name}_discriminator = ({disc_enum}_t)buffer[offset++];\n'
            if oneof.variable:
                result += f'    // {oneof_name} variable-length union: read uint16 length + variant bytes\n'
                result += f'    {{\n'
                result += f'        if (offset + 2 > buffer_size) return 0;\n'
                result += f'        uint16_t _{oneof_name}_len;\n'
                result += f'        memcpy(&_{oneof_name}_len, buffer + offset, 2);\n'
                result += f'        offset += 2;\n'
                result += f'        if (offset + _{oneof_name}_len > buffer_size) return 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'        if (msg->{oneof_name}_discriminator == {disc_val}) {{\n'
                    result += f'            uint16_t _copy = _{oneof_name}_len < {field_size} ? _{oneof_name}_len : {field_size};\n'
                    result += f'            memcpy(&msg->{oneof_name}, buffer + offset, _copy);\n'
                    result += f'        }}\n'
                result += f'        offset += _{oneof_name}_len;  // Always skip full payload\n'
                result += f'    }}\n'
            elif oneof.discriminator_type is not None:
                _trim_label = f'trimmed union read (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union read'
                result += f'    // {oneof_name}: {_trim_label}\n'
                result += f'    {{\n'
                _trailing = oneof_name == list(msg.oneofs.keys())[-1]
                _unk_min = oneof.min_size_override or 0
                result += f'        size_t _{oneof_name}_avail = buffer_size - offset;\n'
                result += f'        size_t _{oneof_name}_adv;\n'
                for _i, (disc_val, field_name, field_size) in enumerate(oneof.variant_info):
                    _min_w = oneof.variant_min_wire(_i)
                    _max_w = oneof.variant_max_wire(_i)
                    _kw = 'if' if _i == 0 else 'else if'
                    result += f'        {_kw} (msg->{oneof_name}_discriminator == {disc_val}) {{\n'
                    if _min_w:
                        result += f'            if (_{oneof_name}_avail < {_min_w}) return 0;\n'
                    _def = oneof.variant_extra[_i][1]
                    if _def:
                        _arr = ', '.join(f'0x{b:02x}' for b in _def)
                        result += f'            static const uint8_t _{oneof_name}_def[{len(_def)}] = {{{_arr}}};\n'
                        result += f'            memcpy(&msg->{oneof_name}, _{oneof_name}_def, {len(_def)});\n'
                    result += f'            size_t _copy = _{oneof_name}_avail < {field_size} ? _{oneof_name}_avail : {field_size};\n'
                    result += f'            memcpy(&msg->{oneof_name}, buffer + offset, _copy);\n'
                    if _trailing:
                        result += f'            _{oneof_name}_adv = _{oneof_name}_avail;\n'
                    else:
                        result += f'            _{oneof_name}_adv = _{oneof_name}_avail < {_max_w} ? _{oneof_name}_avail : {_max_w};\n'
                    result += f'        }}\n'
                result += f'        {"else " if oneof.variant_info else ""}{{\n'
                if _unk_min:
                    result += f'            if (_{oneof_name}_avail < {_unk_min}) return 0;\n'
                if _trailing:
                    result += f'            _{oneof_name}_adv = _{oneof_name}_avail;\n'
                else:
                    result += f'            _{oneof_name}_adv = {_unk_min};\n'
                result += f'        }}\n'
                result += f'        offset += _{oneof_name}_adv;\n'
                result += f'    }}\n'
            else:
                result += f'    // {oneof_name} union payload ({oneof.size} bytes)\n'
                result += f'    if (offset + {oneof.size} > buffer_size) return 0;\n'
                result += f'    memcpy(&msg->{oneof_name}, buffer + offset, {oneof.size});\n'
                result += f'    offset += {oneof.size};\n'
        
        result += f'    return offset;\n'
        result += f'}}\n'
        
        # Generate unified deserialize() function
        result += f'\n/**\n'
        result += f' * Unified deserialize function for {structName}.\n'
        result += f' * Automatically detects whether the buffer contains variable-length or MAX_SIZE encoding.\n'
        result += f' * For MAX_SIZE buffers: uses memcpy (compatible with minimal profiles)\n'
        result += f' * For variable-length buffers: uses {structName}_deserialize_variable()\n'
        result += f' * @param buffer Input buffer\n'
        result += f' * @param buffer_size Size of the input buffer\n'
        result += f' * @param msg Pointer to the message to deserialize into\n'
        result += f' * @return The number of bytes read, or 0 if buffer is invalid\n'
        result += f' */\n'
        result += f'static inline size_t {structName}_deserialize(const uint8_t* buffer, size_t buffer_size, {structName}* msg) {{\n'
        if msg.oneofs:
            # Structs with oneof discriminators: C enum fields are 4 bytes but wire is 1/2 bytes.
            # Always use _deserialize_variable to avoid struct layout mismatch.
            result += f'    return {structName}_deserialize_variable(buffer, buffer_size, msg);\n'
        else:
            result += f'    if (buffer_size == {defineName}_MAX_SIZE) {{\n'
            result += f'        /* MAX_SIZE encoding (from minimal profiles or non-variable encoding) */\n'
            result += f'        memcpy(msg, buffer, {defineName}_MAX_SIZE);\n'
            result += f'        return {defineName}_MAX_SIZE;\n'
            result += f'    }} else {{\n'
            result += f'        /* Variable-length encoding */\n'
            result += f'        return {structName}_deserialize_variable(buffer, buffer_size, msg);\n'
            result += f'    }}\n'
        result += f'}}\n'
        
        # Also generate serialize() function for variable messages
        result += f'\n/**\n'
        result += f' * Serialize a {structName} message.\n'
        result += f' * Automatically uses variable-length encoding.\n'
        result += f' * @param msg Pointer to the message to serialize\n'
        result += f' * @param buffer Output buffer (must be at least {structName}_serialized_size(msg) bytes)\n'
        result += f' * @return The number of bytes written\n'
        result += f' */\n'
        result += f'static inline size_t {structName}_serialize(const {structName}* msg, uint8_t* buffer) {{\n'
        result += f'    return {structName}_serialize_variable(msg, buffer);\n'
        result += f'}}\n'
        
        return result

    @staticmethod
    def _generate_unified_unpack(msg, structName, defineName):
        """Generate unified deserialize() and serialize() functions for non-variable messages with MSG_ID."""
        result = ''
        
        # For variable messages, deserialize() was already generated inline in _generate_variable_functions
        # This method handles non-variable messages
        if not msg.variable:
            result += f'\n/**\n'
            result += f' * Deserialize function for {structName}.\n'
            result += f' * For fixed-size messages: uses memcpy with size validation.\n'
            result += f' * Wire evolution: a buffer shorter than MAX_SIZE (older sender, base fields\n'
            result += f' * only) has its missing extension fields filled with the schema default\n'
            result += f' * (zero if none declared); a buffer longer than MAX_SIZE (newer sender) has\n'
            result += f' * its trailing extension bytes ignored. Callers never need to pad or\n'
            result += f' * truncate the buffer themselves.\n'
            result += f' * @param buffer Input buffer\n'
            result += f' * @param buffer_size Size of the input buffer\n'
            result += f' * @param msg Pointer to the message to deserialize into\n'
            result += f' * @return The number of bytes copied from the buffer\n'
            result += f' */\n'
            result += f'static inline size_t {structName}_deserialize(const uint8_t* buffer, size_t buffer_size, {structName}* msg) {{\n'
            result += f'    /* Fixed-size message - fill any bytes the sender omitted with the schema default (wire evolution) */\n'
            result += f'    size_t copy_len = buffer_size < {defineName}_MAX_SIZE ? buffer_size : {defineName}_MAX_SIZE;\n'
            result += f'    {structName}_init(msg);\n'
            result += f'    if (copy_len > 0) memcpy(msg, buffer, copy_len);\n'
            result += f'    return copy_len;\n'
            result += f'}}\n'
            
            # Also add serialize() for non-variable messages
            result += f'\n/**\n'
            result += f' * Serialize function for {structName}.\n'
            result += f' * For fixed-size messages: uses memcpy\n'
            result += f' * @param msg Pointer to the message to serialize\n'
            result += f' * @param buffer Output buffer (must be at least {defineName}_MAX_SIZE bytes)\n'
            result += f' * @return The number of bytes written\n'
            result += f' */\n'
            result += f'static inline size_t {structName}_serialize(const {structName}* msg, uint8_t* buffer) {{\n'
            result += f'    memcpy(buffer, msg, {defineName}_MAX_SIZE);\n'
            result += f'    return {defineName}_MAX_SIZE;\n'
            result += f'}}\n'
        
        return result

    @staticmethod
    def get_initializer(msg, null_init):
        if not msg.fields:
            return '{0}'

        parts = []
        for field in msg.fields:
            parts.append(field.get_initializer(null_init))
        return '{' + ', '.join(parts) + '}'


class FileCGen():
    """C output of one package: a header per enum and per message/struct in
    ``<package>/<Type>.h``, and the package header ``<package>.structframe.h`` that includes
    them all and adds the package-wide declarations (package ID, constants, ``WIRE_HASH``,
    ``<package>_get_message_info``).

    A per-type header includes only the headers of the types it uses, so a source file that
    includes just the messages it needs is not rebuilt when other messages change.
    """

    EXT = 'h'

    @staticmethod
    def type_header_path(package_name, type_name):
        """Path of a type's header, relative to the output directory ('/'-separated)."""
        return f'{package_name}/{type_name}.{FileCGen.EXT}'

    @staticmethod
    def _type_header(package, kind, name, includes, body, tail=''):
        out = ['/* Automatically generated struct frame header */\n',
               '/* Generated by struct-frame %s. */\n' % version,
               f'/* {kind} {name} of package {package.name}. {package.name}.structframe.h '
               f'includes every type of the package. */\n\n',
               '#pragma once\n']
        out += [f'#include {inc}\n' for inc in includes]
        out += ['\n#ifdef __cplusplus\nextern "C" {\n#endif\n\n', body,
                '#ifdef __cplusplus\n}\n#endif\n', tail]
        return ''.join(out)

    @staticmethod
    def generate_type_headers(package, equality=False):
        """{path relative to the output directory: content} of the package's per-type headers."""
        files = {}
        base = ['<stdbool.h>', '<stdint.h>', '<stddef.h>',
                '"../frame_base.h"  /* message_info_t, frame_msg_info_t */']
        for enum in package.enums.values():
            files[FileCGen.type_header_path(package.name, enum.name)] = FileCGen._type_header(
                package, 'Enum', enum.name, ['<stdint.h>'], EnumCGen.generate(enum) + '\n')

        # Packing is decided for the whole package (a packed struct must not embed an
        # unpacked one): structs are packed unless every message is variable, in which case
        # serialization goes field by field and never relies on the struct layout.
        packed_structs = not all(m.variable for m in package.messages.values())
        for msg in package.messages.values():
            includes = list(base)
            if equality:
                includes.append('<string.h>')
            if _lit.message_needs_math(msg):
                includes.append('<math.h>  /* INFINITY / NAN */')
            includes += ['"%s"' % type_header_include(package.name, dep_pkg, dep_name, FileCGen.EXT)
                         for dep_pkg, dep_name in message_type_dependencies(msg)]
            struct_name = '%s%s' % (pascal_case(msg.package), msg.name)
            body = ''
            # Enums declared in the message (flattened for C) and field_order discriminators.
            for enum in msg.enums.values():
                body += EnumCGen.generate_nested_for_c(enum, struct_name) + '\n\n'
            for oneof in msg.oneofs.values():
                body += OneOfCGen.generate_discriminator_enum(oneof, struct_name, package)
            struct = MessageCGen.generate(msg, package, equality, packed_structs)
            if packed_structs:
                struct = '#pragma pack(push, 1)\n' + struct + '#pragma pack(pop)\n'
            body += struct + '\n'
            tail = ''
            if msg.id is not None:
                tail = ''.join(FileCGen._typed_writers([msg], '"../frame_profiles.h"'))
            kind = 'Message' if msg.id is not None else 'Struct'
            files[FileCGen.type_header_path(package.name, msg.name)] = FileCGen._type_header(
                package, kind, msg.name, includes, body, tail)
        return files

    @staticmethod
    def generate(package, imported_packages=None, equality=False):
        """The package header: includes every per-type header (see generate_type_headers)."""
        yield '/* Automatically generated struct frame header */\n'
        yield '/* Generated by struct-frame %s. */\n\n' % version
        yield format_file_docs(package, '// ')

        yield '#pragma once\n'
        yield '#include <stdbool.h>\n'
        yield '#include <stdint.h>\n'
        yield '#include "frame_base.h"  // For message_info_t\n'
        yield '#include <stddef.h>\n'

        if _lit.consts_need_math(package):
            yield '#include <math.h>  /* INFINITY / NAN */\n'
        # Include generated headers for imported packages (enables language server navigation)
        if imported_packages:
            for pkg_name in imported_packages:
                yield '#include "%s.structframe.h"\n' % pkg_name

        types = list(package.enums) + list(package.messages)
        if types:
            yield ('\n/* One header per type. A source file that includes only the types it uses,\n'
                   f' *   #include "{FileCGen.type_header_path(package.name, types[-1])}"\n'
                   ' * is not rebuilt when other types of the package change. */\n')
            for name in types:
                yield '#include "%s"\n' % FileCGen.type_header_path(package.name, name)

        yield '\n'
        yield '#ifdef __cplusplus\n'
        yield 'extern "C" {\n'
        yield '#endif\n\n'

        # Add package ID constant if present
        if package.package_id is not None:
            pkg_name_upper = camel_to_snake_case(package.name).upper()
            yield f'/* Package ID for extended message IDs */\n'
            yield f'#define {pkg_name_upper}_PACKAGE_ID {package.package_id}\n\n'

        consts = _lit.package_consts(package)
        if consts:
            prefix = camel_to_snake_case(package.name).upper()
            yield '/* Constants */\n'
            for const in consts:
                for line in _lit.doc_lines(const.comments):
                    yield f'/* {line} */\n' if line else '\n'
                yield _lit.c_const_define(f'{prefix}_{_lit.const_name(const)}', const.const_type,
                                          const.value) + '\n'
            yield '\n'

        # Add default initializers if needed
        # if package.messages:
        #    yield '/* Initializer values for message structs */\n'
        #    for key, msg in package.messages.items():
        #        identifier = '%s_%s_init_default' % (package.name, _style_c.struct_name(msg.name))
        #        yield '#define %-40s %s\n' % (identifier, MessageCGen.get_initializer(msg, False))
        #    for key, msg in package.messages.items():
        #        identifier = '%s_%s_init_zero' % (package.name, _style_c.struct_name(msg.name))
        #        yield '#define %-40s %s\n' % (identifier, msg.get_initializer(True))
        #    yield '\n'

        if package.messages:
            pkg_fn_name = f'{camel_to_snake_case(package.name)}_get_message_info'
            if package.package_id is not None:
                # When using package ID, message ID is 16-bit (package_id << 8 | msg_id)
                yield '/**\n'
                yield ' * Get message info (size and magic numbers) for a given message ID.\n'
                yield ' * @param msg_id The 16-bit message ID (pkg_id << 8 | msg_id)\n'
                yield ' * @param info Pointer to message_info_t struct to fill\n'
                yield ' * @return true if message ID is known, false otherwise\n'
                yield ' */\n'
                yield f'static inline bool {pkg_fn_name}(uint16_t msg_id, message_info_t* info) {{\n'
                yield '    /* Extract package ID and message ID from 16-bit message ID */\n'
                yield '    uint8_t pkg_id = (uint8_t)(msg_id >> 8);\n'
                yield '    uint8_t local_msg_id = (uint8_t)(msg_id & 0xFF);\n'
                yield '    \n'
                pkg_name_upper = camel_to_snake_case(package.name).upper()
                yield f'    /* Check if this is our package */\n'
                yield f'    if (pkg_id != {pkg_name_upper}_PACKAGE_ID) {{\n'
                yield f'        return false;\n'
                yield f'    }}\n'
                yield '    \n'
                yield '    switch (local_msg_id) {\n'
            else:
                # Flat namespace mode: 8-bit message ID
                yield '/**\n'
                yield ' * Get message info (size and magic numbers) for a given message ID.\n'
                yield ' * @param msg_id The message ID\n'
                yield ' * @param info Pointer to message_info_t struct to fill\n'
                yield ' * @return true if message ID is known, false otherwise\n'
                yield ' */\n'
                yield f'static inline bool {pkg_fn_name}(uint16_t msg_id, message_info_t* info) {{\n'
                yield '    switch (msg_id) {\n'
            
            for key, msg in package.sortedMessages().items():
                name = '%s_%s' % (camel_to_snake_case(
                    msg.package).upper(), camel_to_snake_case(msg.name).upper())
                if msg.id is not None:
                    if package.package_id is not None:
                        # When using package ID, compare against local message ID
                        yield '        case %d:\n' % msg.id
                    else:
                        # No package ID, compare against full message ID constant
                        yield '        case %s_MSG_ID:\n' % name

                    # Get magic bytes values
                    magic1 = '0'
                    magic2 = '0'
                    if msg.magic_bytes:
                        magic1 = f'{name}_MAGIC1'
                        magic2 = f'{name}_MAGIC2'

                    yield f'            info->size = {name}_MAX_SIZE;\n'
                    yield f'            info->base_size = {name}_BASE_SIZE;\n'
                    # F6: min_size for range-check in cnt_len_errors (MIN_SIZE for variable, BASE_SIZE otherwise)
                    if msg.variable:
                        yield f'            info->min_size = {name}_MIN_SIZE;\n'
                    else:
                        yield f'            info->min_size = {name}_BASE_SIZE;\n'
                    yield f'            info->magic1 = {magic1};\n'
                    yield f'            info->magic2 = {magic2};\n'
                    yield '            return true;\n'

            yield '        default: break;\n'
            yield '    }\n'
            yield '    return false;\n'
            yield '}\n'

            # Provide an unprefixed alias `get_message_info` resolving to this
            # package's function. When a package header is included after other
            # package headers (which also define this macro), the alias is
            # redefined so the most-recently-included package wins. This
            # preserves backward compatibility with downstream code that uses
            # the unprefixed name while avoiding the duplicate function-symbol
            # error that occurs when multiple package headers are included in
            # one translation unit.
            yield '\n'
            yield '#ifdef get_message_info\n'
            yield '#  undef get_message_info\n'
            yield '#endif\n'
            yield f'#define get_message_info {pkg_fn_name}\n'

        yield '\n#ifdef __cplusplus\n'
        yield '}\n'
        yield '#endif\n'

    @staticmethod
    def _typed_writers(messages, profiles_include='"frame_profiles.h"'):
        """Emit <Type>_write / <Type>_write_ext: frame one message with a buffer_writer_t.

        They fill in the message ID, package ID, base size and checksum magic bytes, which
        callers of buffer_writer_write otherwise pass by hand. C only: C++ code uses the C++
        generator, and the C profile header uses designated initializers.
        """
        yield '\n#ifndef __cplusplus\n'
        yield f'#include {profiles_include}\n\n'
        yield '/* Typed frame writers. Each serializes the message straight into the writer\'s\n'
        yield ' * buffer and frames it with the writer\'s profile, filling in the message ID,\n'
        yield ' * package ID and checksum magic bytes. They return the number of bytes written,\n'
        yield ' * or 0 when the frame does not fit or the profile cannot carry the message ID. */\n'
        for msg in messages:
            struct_name = '%s%s' % (pascal_case(msg.package), msg.name)
            define = '%s_%s' % (camel_to_snake_case(msg.package).upper(),
                                camel_to_snake_case(msg.name).upper())
            magic1 = f'{define}_MAGIC1' if msg.magic_bytes else '0'
            magic2 = f'{define}_MAGIC2' if msg.magic_bytes else '0'
            yield (f'static inline size_t {struct_name}_write_ext(buffer_writer_t* writer, '
                   f'const {struct_name}* msg,\n'
                   f'        uint8_t seq, uint8_t sys_id, uint8_t comp_id) {{\n')
            yield f'    uint8_t* payload = buffer_writer_payload_slot(writer, {define}_MAX_SIZE);\n'
            yield '    size_t size;\n'
            yield '    if (payload == NULL) return 0;\n'
            if msg.variable:
                yield '    if (writer->config->payload.has_length) {\n'
                yield f'        size = {struct_name}_serialize(msg, payload);\n'
                yield '    } else {\n'
                yield '        /* No length field: receivers read MAX_SIZE bytes, the packed struct.\n'
                yield '         * A struct laid out differently (oneof, --no_packed) cannot be sent. */\n'
                yield f'        if (sizeof(*msg) != {define}_MAX_SIZE) return 0;\n'
                yield f'        memcpy(payload, msg, {define}_MAX_SIZE);\n'
                yield f'        size = {define}_MAX_SIZE;\n'
                yield '    }\n'
            else:
                yield f'    size = {struct_name}_serialize(msg, payload);\n'
            yield (f'    return buffer_writer_write_ext(writer, {define}_MSG_ID, payload, size,\n'
                   f'        seq, sys_id, comp_id, (uint8_t)(({define}_MSG_ID >> 8) & 0xFF),\n'
                   f'        {define}_BASE_SIZE, {magic1}, {magic2});\n')
            yield '}\n'
            yield (f'static inline size_t {struct_name}_write(buffer_writer_t* writer, '
                   f'const {struct_name}* msg) {{\n')
            yield f'    return {struct_name}_write_ext(writer, msg, 0, 0, 0);\n'
            yield '}\n'
        yield '#endif /* !__cplusplus */\n'


class TestCGen():
    """Generator for C round-trip test code with deterministic dummy values.

    Emits two files per package:
      * ``<pkg>.tests.h`` – header with ``create_test_*`` factories and
        ``roundtrip_*`` per-message test functions.
      * ``test_roundtrip_<pkg>.c`` – tiny ``main()`` that invokes the runner.
    """

    @staticmethod
    def _dummy_value(field, index=0):
        """Return a C literal for a dummy value of *field*'s type, or None when
        the type cannot be assigned by a single literal (nested struct)."""
        type_name = field.field_type
        type_values = {
            "uint8":  f"(uint8_t){(42 + index) % 256}",
            "int8":   f"(int8_t){(42 + index) % 128}",
            "uint16": f"(uint16_t){1000 + index}",
            "int16":  f"(int16_t){500 + index}",
            "uint32": f"{123456 + index}U",
            "int32":  f"{123456 + index}",
            "uint64": f"{9876543210 + index}ULL",
            "int64":  f"{9876543210 + index}LL",
            "float":  f"{3.14159 + index}f",
            "double": f"{2.718281828 + index}",
            "bool":   "true" if index % 2 == 0 else "false",
        }
        if type_name in type_values:
            return type_values[type_name]
        if field.is_enum:
            if getattr(field, 'type_message', None):
                pkg_prefix = pascal_case(field.type_package if field.type_package else field.package)
                return f'({pkg_prefix}{field.type_message}{type_name}_t)0'
            pkg_prefix = pascal_case(field.type_package if field.type_package else field.package)
            return f'({pkg_prefix}{type_name}_t)0'
        # Nested struct - cannot init with single literal; leave zero-initialised
        return None

    @staticmethod
    def _generate_field_init(field, prefix="msg", index=0):
        var_name = field.name
        type_name = field.field_type
        out = ""

        if field.is_array:
            if type_name in ("string", "bytes"):
                if field.size_option is not None:
                    count = min(field.size_option, 3)
                    for i in range(count):
                        out += c_copy_test_text(f'{prefix}.{var_name}[{i}]', f'test_{i}', field.element_size)
                elif field.max_size is not None:
                    count = min(field.max_size, 3)
                    out += f'    {prefix}.{var_name}.count = {count};\n'
                    for i in range(count):
                        out += c_copy_test_text(f'{prefix}.{var_name}.data[{i}]', f'test_{i}', field.element_size)
            else:
                dummy = TestCGen._dummy_value(field, 0)
                if field.size_option is not None:
                    count = min(field.size_option, 3)
                    if dummy is not None:
                        for i in range(count):
                            out += f'    {prefix}.{var_name}[{i}] = {TestCGen._dummy_value(field, i)};\n'
                    # else: nested struct array – leave zero-initialised
                elif field.max_size is not None:
                    count = min(field.max_size, 3)
                    out += f'    {prefix}.{var_name}.count = {count};\n'
                    if dummy is not None:
                        for i in range(count):
                            out += f'    {prefix}.{var_name}.data[{i}] = {TestCGen._dummy_value(field, i)};\n'
                    # else: nested struct array – leave .data zero-initialised
        elif type_name in ("string", "bytes"):
            if field.size_option is not None:
                out += c_copy_test_text(f'{prefix}.{var_name}', 'test_string', field.size_option)
            elif field.max_size is not None:
                # Clamp the test string to the field's max_size so length stays
                # within capacity (a length > max_size is rejected by decoders).
                test_str = "test_string"[:field.max_size]
                out += f'    {prefix}.{var_name}.length = {len(test_str)};\n'
                out += f'    memcpy({prefix}.{var_name}.data, "{test_str}", {len(test_str)});\n'
        else:
            dummy = TestCGen._dummy_value(field, index)
            if dummy is not None:
                out += f'    {prefix}.{var_name} = {dummy};\n'
            # else: nested struct – leave zero-initialised
        return out

    @staticmethod
    def _generate_oneof_init(oneof_name, oneof, prefix):
        """Populate the first variant of *oneof* and select it via the discriminator."""
        if not oneof.fields:
            return ""
        variant_name, variant = next(iter(oneof.fields.items()))
        out = ""
        if oneof.auto_discriminator and oneof.variant_info:
            out += f'    {prefix}.{oneof_name}_discriminator = {oneof.variant_info[0][0]};\n'
        out += TestCGen._generate_field_init(variant, f"{prefix}.{oneof_name}", 0)
        return out

    @staticmethod
    def _struct_name(msg):
        return '%s%s' % (pascal_case(msg.package), msg.name)

    @staticmethod
    def _define_name(msg):
        return '%s_%s' % (camel_to_snake_case(msg.package).upper(),
                          camel_to_snake_case(msg.name).upper())

    @staticmethod
    def generate(package):
        """Generate the ``<pkg>.tests.h`` header content."""
        yield '/* Automatically generated round-trip test header for struct-frame messages. */\n'
        yield f'/* Generated by struct-frame {version}. */\n\n'
        yield '#pragma once\n\n'
        yield '#include <stdio.h>\n'
        yield '#include <string.h>\n'
        yield '#include <stdint.h>\n'
        yield '#include <stdbool.h>\n'
        yield '#include <stddef.h>\n\n'
        yield f'#include "{package.name}.structframe.h"\n'
        yield '#include "frame_profiles.h"\n\n'

        # Profile descriptor table - mirrors the Python/C++ profile entries.
        yield '/* Profile descriptor used by the round-trip runner. */\n'
        yield 'typedef struct sf_profile_entry {\n'
        yield '    const char* name;\n'
        yield '    profile_config_t config;\n'
        yield '    bool has_pkg_id;\n'
        yield '    bool has_length;\n'
        yield '    long max_payload;  /* -1 == unlimited */\n'
        yield '} sf_profile_entry_t;\n\n'

        yield 'static const sf_profile_entry_t SF_TEST_PROFILES[] = {\n'
        yield '    {"ProfileStandard", PROFILE_STANDARD_CONFIG, false, true,  255},\n'
        yield '    {"ProfileSensor",   PROFILE_SENSOR_CONFIG,   false, false, -1},\n'
        yield '    {"ProfileIPC",      PROFILE_IPC_CONFIG,      false, false, -1},\n'
        yield '    {"ProfileBulk",     PROFILE_BULK_CONFIG,     true,  true,  65535},\n'
        yield '    {"ProfileNetwork",  PROFILE_NETWORK_CONFIG,  true,  true,  65535},\n'
        yield '};\n'
        yield '#define SF_TEST_PROFILE_COUNT (sizeof(SF_TEST_PROFILES) / sizeof(SF_TEST_PROFILES[0]))\n\n'

        # Every message with an id is round-tripped, including messages with a ``oneof``:
        # the first variant of each oneof is populated and its discriminator set.
        testable_messages = [(key, msg) for key, msg in package.sortedMessages().items()
                             if msg.id is not None]

        # create_test_<msg>() factories
        for key, msg in testable_messages:
            structName = TestCGen._struct_name(msg)
            yield f'/* Create a deterministic test instance of {structName}. */\n'
            yield f'static inline {structName} sf_create_test_{camel_to_snake_case(msg.name)}(void) {{\n'
            yield f'    {structName} msg;\n'
            yield f'    memset(&msg, 0, sizeof(msg));\n'
            field_index = 0
            for fkey, field in msg.fields.items():
                yield TestCGen._generate_field_init(field, "msg", field_index)
                field_index += 1
            for oneof_name, oneof in getattr(msg, 'oneofs', {}).items():
                yield TestCGen._generate_oneof_init(oneof_name, oneof, "msg")
            yield '    return msg;\n'
            yield '}\n\n'

        # Per-message round-trip tests.
        # Tri-state result so the runner can tell a profile-incompatible SKIP
        # apart from a genuine PASS (a skip must NOT count as a pass).
        yield '#define SF_RT_FAIL 0\n'
        yield '#define SF_RT_PASS 1\n'
        yield '#define SF_RT_SKIP 2\n\n'
        for key, msg in testable_messages:
            structName = TestCGen._struct_name(msg)
            defineName = TestCGen._define_name(msg)
            snake = camel_to_snake_case(msg.name)
            magic1 = f'{defineName}_MAGIC1' if msg.magic_bytes else '0'
            magic2 = f'{defineName}_MAGIC2' if msg.magic_bytes else '0'

            yield f'/* Round-trip {structName} through *p*. Returns SF_RT_PASS / SF_RT_FAIL / SF_RT_SKIP. */\n'
            yield f'static inline int sf_roundtrip_{snake}(const sf_profile_entry_t* p, bool verbose) {{\n'
            yield f'    if (!p->has_pkg_id && ({defineName}_MSG_ID > 255)) {{\n'
            yield f'        if (verbose) printf("[SKIP] {structName} (%s): msg_id > 255 needs has_pkg_id\\n", p->name);\n'
            yield f'        return SF_RT_SKIP;\n'
            yield f'    }}\n'
            yield f'    if (p->max_payload >= 0 && ({defineName}_MAX_SIZE > p->max_payload)) {{\n'
            yield f'        if (verbose) printf("[SKIP] {structName} (%s): exceeds max_payload\\n", p->name);\n'
            yield f'        return SF_RT_SKIP;\n'
            yield f'    }}\n'
            yield f'\n'
            yield f'    {structName} orig = sf_create_test_{snake}();\n'
            yield f'\n'
            yield f'    /* Serialise payload according to profile encoding. */\n'
            yield f'    uint8_t payload[{defineName}_MAX_SIZE];\n'
            yield f'    size_t payload_size;\n'
            yield f'    if (p->has_length) {{\n'
            yield f'        payload_size = {structName}_serialize(&orig, payload);\n'
            yield f'    }} else {{\n'
            yield f'        /* No length field: receivers read MAX_SIZE bytes, the packed struct. A struct\n'
            yield f'         * laid out differently (oneof, min_size) cannot be sent; {structName}_write\n'
            yield f'         * refuses it too, and copying MAX_SIZE bytes would read past the struct. */\n'
            yield f'        if (sizeof(orig) != {defineName}_MAX_SIZE) {{\n'
            yield f'            if (verbose) printf("[SKIP] {structName} (%s): layout differs from the wire, needs a length field\\n", p->name);\n'
            yield f'            return SF_RT_SKIP;\n'
            yield f'        }}\n'
            yield f'        memcpy(payload, &orig, {defineName}_MAX_SIZE);\n'
            yield f'        payload_size = {defineName}_MAX_SIZE;\n'
            yield f'    }}\n'
            yield f'\n'
            yield f'    /* Encode framed bytes into a fresh buffer. */\n'
            yield f'    uint8_t buffer[{defineName}_MAX_SIZE + 256];\n'
            yield f'    buffer_writer_t writer;\n'
            yield f'    buffer_writer_init(&writer, &p->config, buffer, sizeof(buffer));\n'
            yield f'\n'
            yield f'    uint16_t full_id = (uint16_t){defineName}_MSG_ID;\n'
            yield f'    uint8_t msg_id_byte = (uint8_t)(full_id & 0xFF);\n'
            yield f'    uint8_t pkg_id_byte = (uint8_t)((full_id >> 8) & 0xFF);\n'
            yield f'\n'
            yield f'    size_t written = buffer_writer_write_ext(&writer, msg_id_byte,\n'
            yield f'                                         payload, payload_size,\n'
            yield f'                                         0, 0, 0, pkg_id_byte,\n'
            yield f'                                         (size_t){defineName}_BASE_SIZE,\n'
            yield f'                                         (uint8_t)({magic1}), (uint8_t)({magic2}));\n'
            yield f'    if (written == 0) {{\n'
            yield f'        printf("[FAIL] {structName} (%s): encode failed\\n", p->name);\n'
            yield f'        return SF_RT_FAIL;\n'
            yield f'    }}\n'
            yield f'\n'
            yield f'    /* Decode the framed bytes back into a struct. */\n'
            yield f'    buffer_reader_t reader;\n'
            yield f'    buffer_reader_init(&reader, &p->config, buffer, written, {camel_to_snake_case(package.name)}_get_message_info);\n'
            yield f'    frame_msg_info_t info = buffer_reader_next(&reader);\n'
            yield f'    if (!info.valid) {{\n'
            yield f'        printf("[FAIL] {structName} (%s): parse failed\\n", p->name);\n'
            yield f'        return SF_RT_FAIL;\n'
            yield f'    }}\n'
            yield f'    if (info.msg_id != full_id) {{\n'
            yield f'        printf("[FAIL] {structName} (%s): msg_id mismatch (expected %u, got %u)\\n",\n'
            yield f'               p->name, (unsigned)full_id, (unsigned)info.msg_id);\n'
            yield f'        return SF_RT_FAIL;\n'
            yield f'    }}\n'
            yield f'\n'
            yield f'    {structName} decoded;\n'
            yield f'    memset(&decoded, 0, sizeof(decoded));\n'
            yield f'    if ({structName}_deserialize(info.msg_data, info.msg_len, &decoded) == 0) {{\n'
            yield f'        printf("[FAIL] {structName} (%s): deserialize failed\\n", p->name);\n'
            yield f'        return SF_RT_FAIL;\n'
            yield f'    }}\n'
            yield f'\n'
            yield f'    /* Compare via re-serialised bytes (handles padding in unused tail). */\n'
            yield f'    uint8_t orig_buf[{defineName}_MAX_SIZE];\n'
            yield f'    uint8_t dec_buf[{defineName}_MAX_SIZE];\n'
            yield f'    size_t a = {structName}_serialize(&orig, orig_buf);\n'
            yield f'    size_t b = {structName}_serialize(&decoded, dec_buf);\n'
            yield f'    if (a != b || memcmp(orig_buf, dec_buf, a) != 0) {{\n'
            yield f'        printf("[FAIL] {structName} (%s): decoded data differs from original\\n", p->name);\n'
            yield f'        return SF_RT_FAIL;\n'
            yield f'    }}\n'
            yield f'\n'
            yield f'    if (verbose) printf("[PASS] {structName} (%s)\\n", p->name);\n'
            yield f'    return SF_RT_PASS;\n'
            yield f'}}\n\n'

        # Master runner
        yield f'#define SF_TEST_MESSAGE_COUNT {len(testable_messages)}\n\n'
        # Runs all message tests for one profile. Profile-incompatible messages
        # are counted in *out_skipped* (NOT as passes); tested[i] is set when
        # message i round-trips so the caller can verify each is exercised somewhere.
        yield 'static inline size_t sf_run_all_tests_for_profile(const sf_profile_entry_t* p, bool* tested, size_t* out_skipped, bool verbose) {\n'
        yield '    size_t passed = 0;\n'
        yield '    size_t skipped = 0;\n'
        if testable_messages:
            yield '    int rt;\n'
        else:
            yield '    (void)p; (void)tested;  /* no message to round-trip */\n'
        for idx, (key, msg) in enumerate(testable_messages):
            snake = camel_to_snake_case(msg.name)
            yield f'    rt = sf_roundtrip_{snake}(p, verbose);\n'
            yield f'    if (rt == SF_RT_SKIP) skipped++; else if (rt == SF_RT_PASS) {{ passed++; tested[{idx}] = true; }}\n'
        yield '    *out_skipped = skipped;\n'
        yield '    if (verbose) printf("  -> %zu/%zu passed (%zu skipped)\\n", passed, (size_t)SF_TEST_MESSAGE_COUNT - skipped, skipped);\n'
        yield '    return passed;\n'
        yield '}\n\n'

        yield 'static inline bool sf_run_roundtrip_all_profiles(bool verbose) {\n'
        yield '    bool all_ok = true;\n'
        if testable_messages:
            yield '    bool tested[SF_TEST_MESSAGE_COUNT];\n'
            yield '    for (size_t i = 0; i < (size_t)SF_TEST_MESSAGE_COUNT; i++) tested[i] = false;\n'
        else:
            yield '    bool tested[1] = {false};  /* no message to round-trip */\n'
        yield '    for (size_t i = 0; i < SF_TEST_PROFILE_COUNT; i++) {\n'
        yield '        const sf_profile_entry_t* p = &SF_TEST_PROFILES[i];\n'
        yield '        if (verbose) printf("\\n--- %s ---\\n", p->name);\n'
        yield '        size_t skipped = 0;\n'
        yield '        size_t passed = sf_run_all_tests_for_profile(p, tested, &skipped, verbose);\n'
        yield '        size_t expected = (size_t)SF_TEST_MESSAGE_COUNT - skipped;\n'
        yield '        if (passed != expected) {\n'
        yield '            all_ok = false;\n'
        yield f'            printf("[FAIL] %s: %zu/%zu passed (%zu skipped)\\n", p->name, passed, expected, skipped);\n'
        yield '        } else if (verbose) {\n'
        yield f'            printf("[OK] %s: %zu/%zu passed (%zu skipped)\\n", p->name, passed, expected, skipped);\n'
        yield '        }\n'
        yield '    }\n'
        if testable_messages:
            yield '    /* Messages skipped under every profile are not exercised by this\n'
            yield '     * generated suite (e.g. cross-package messages the per-package\n'
            yield '     * registry cannot resolve). Reported loudly but non-fatally -- a\n'
            yield '     * profile that *attempts* a message and fails is caught above. */\n'
            yield '    for (size_t i = 0; i < (size_t)SF_TEST_MESSAGE_COUNT; i++) {\n'
            yield '        if (!tested[i]) printf("[WARN] message index %zu skipped under every profile, not exercised\\n", i);\n'
            yield '    }\n'
        yield '    return all_ok;\n'
        yield '}\n'

    @staticmethod
    def generate_roundtrip_main(package):
        """Generate the standalone ``test_roundtrip_<pkg>.c`` file."""
        yield '/* Automatically generated round-trip test runner for struct-frame messages. */\n'
        yield f'/* Generated by struct-frame {version}. */\n\n'
        yield '#include <stdio.h>\n'
        yield '#include <string.h>\n'
        yield f'#include "{package.name}.tests.h"\n\n'
        yield 'int main(int argc, char** argv) {\n'
        yield '    bool verbose = false;\n'
        yield '    for (int i = 1; i < argc; i++) {\n'
        yield '        if (strcmp(argv[i], "-v") == 0 || strcmp(argv[i], "--verbose") == 0) {\n'
        yield '            verbose = true;\n'
        yield '        }\n'
        yield '    }\n\n'
        yield f'    printf("Running round-trip tests for package \'{package.name}\' across 5 profiles...\\n");\n'
        yield '    bool ok = sf_run_roundtrip_all_profiles(verbose);\n'
        yield '    if (ok) {\n'
        yield f'        printf("[TEST PASSED] All round-trip tests for \'{package.name}\' succeeded.\\n");\n'
        yield '        return 0;\n'
        yield '    } else {\n'
        yield f'        printf("[TEST FAILED] Round-trip tests for \'{package.name}\' had failures.\\n");\n'
        yield '        return 1;\n'
        yield '    }\n'
        yield '}\n'
