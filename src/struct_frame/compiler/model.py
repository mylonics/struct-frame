"""The schema model: packages, messages, fields, enums, oneofs and constants, their
validation, defaults and magic numbers."""

import os
import struct
from struct_frame import language_facts as facts
from struct_frame.language_facts import INTEGER_RANGES

from struct_frame.compiler.state import package_imports

def location(obj, line=None):
    """``path:line:col: `` for a parsed element (or ``path: ``), for error messages."""
    path = getattr(obj, "source_file", None)
    col = getattr(obj, "col", None) if line is None else None
    line = line if line is not None else getattr(obj, "line", None)
    if path and line:
        return f"{path}:{line}:{col}: " if col else f"{path}:{line}: "
    return f"{path}: " if path else ""


current_error_field = ""
current_error_message = ""

# Built-in types (from language_facts.PRIMITIVES). string/bytes have no fixed size; the
# 4 here is a placeholder that Field.validate replaces with the [size]/[max_size] size.
default_types = {
    name: {"size": size if size is not None else 4}
    for name, (_kind, size) in facts.PRIMITIVES.items()
}

# Type codes for magic number calculation
type_codes = {
    "uint8": 1,
    "int8": 2,
    "uint16": 3,
    "int16": 4,
    "uint32": 5,
    "int32": 6,
    "bool": 7,
    "float": 8,
    "double": 9,
    "int64": 10,
    "uint64": 11,
    "string": 12,
    "bytes": 14,  # Raw byte array (distinct from string for magic number purposes)
    "enum": 13,  # Fixed code for all enum types (name-independent)
}

# Little-endian struct.pack() format codes per scalar wire type, used to encode
# [default = ...] literals into the wire-format byte pattern (see
# Message.default_bytes / _field_default_bytes below). Enum fields are always
# packed as a single byte ("B"), matching Enum.size (== 1) everywhere else.
wire_struct_format = {
    "uint8": "B",
    "int8": "b",
    "uint16": "H",
    "int16": "h",
    "uint32": "I",
    "int32": "i",
    "uint64": "Q",
    "int64": "q",
    "bool": "B",
    "float": "f",
    "double": "d",
}

# INTEGER_RANGES (imported from language_facts above): inclusive (min, max) value
# ranges for integer field types, used to validate [default = N] literals.


def checksum_name(message):
    """The name a struct or message contributes to the magic bytes of messages that embed it:
    its ``[legacy_name = ...]`` when given, otherwise its name."""
    return getattr(message, 'legacy_name', None) or message.name


def _message_type_code(field):
    """Magic-byte type code of a struct- or message-typed field."""
    ref = getattr(field, 'type_ref', None)
    name = checksum_name(ref) if ref is not None and hasattr(ref, 'fields') else field.field_type
    return sum(ord(c) for c in name) % 256


def calculate_magic_numbers(message):
    """
    Calculate two magic number bytes for a message based on field types and positions.
    This ensures the checksum starts with non-zero values unique to each message structure.

    The magic numbers are calculated using a Fletcher-like algorithm over:
    - Field type codes (not field names). A struct or message type contributes a code
      derived from its name, or from its ``[legacy_name = ...]`` when it has one, so a
      renamed type can keep the magic bytes of the messages that embed it.
    - Field positions
    - Field sizes

    Extension fields (Message.extensions_start, set by `option extensions_start = N;`)
    are excluded from the magic number computation: extending the message by appending
    new fields past `extensions_start` does not change the magic, so older parsers can
    still validate the base portion. Extension bytes are mixed into the runtime CRC
    *after* the magic, so the extension data is still covered by the checksum.

    Returns: tuple (byte1, byte2)
    """
    magic1 = 0
    magic2 = 0

    position = 0
    for field_name, field in message.fields.items():
        if getattr(field, 'is_extension', False):
            continue
        # Get type code
        if field.field_type in type_codes:
            type_code = type_codes[field.field_type]
        elif getattr(field, 'is_enum', False):
            # All enum types share the same type code regardless of name:
            # renaming an enum or moving it inline doesn't change the wire layout.
            type_code = type_codes["enum"]
        else:
            # For nested message types, use a hash of the type name so that
            # different message types still get different codes.
            type_code = _message_type_code(field)

        # Incorporate type code, position, and size into magic numbers
        # Use Fletcher-like algorithm but ensure non-zero result
        magic1 = (magic1 + type_code + position + 1) & 0xFF
        magic2 = (magic2 + magic1) & 0xFF

        position += 1

    # Handle oneofs — extension fields inside a oneof are excluded from the
    # magic computation just like top-level extension fields, so adding oneof
    # extension variants doesn't change the magic bytes that older parsers see.
    for oneof_name, oneof in message.oneofs.items():
        for field_name, field in oneof.fields.items():
            if getattr(field, 'is_extension', False):
                continue
            if field.field_type in type_codes:
                type_code = type_codes[field.field_type]
            elif getattr(field, 'is_enum', False):
                type_code = type_codes["enum"]
            else:
                type_code = _message_type_code(field)

            magic1 = (magic1 + type_code + position + 1) & 0xFF
            magic2 = (magic2 + magic1) & 0xFF

            position += 1

    # Ensure magic numbers are non-zero
    # If they are zero, use a default non-zero value
    if magic1 == 0:
        magic1 = 0x5A  # Default non-zero magic byte
    if magic2 == 0:
        magic2 = 0xA5  # Default non-zero magic byte

    return (magic1, magic2)


def _coerce_scalar_default(field_type, raw_value):
    """Validate/coerce a field's default literal against a scalar field_type.

    `raw_value` is the evaluated literal from the schema (bool, int, float or str;
    see schema.lower). Returns (True, coerced_value) on success, or
    (False, error_message) on failure. Does not handle enum types; callers check
    `field.is_enum` separately.
    """
    if field_type == "bool":
        if not isinstance(raw_value, bool):
            return False, f"default value must be a bool literal (true/false), got {raw_value!r}"
        return True, raw_value

    if field_type in INTEGER_RANGES:
        # bool is a subclass of int in Python -- must reject it explicitly.
        if isinstance(raw_value, bool) or not isinstance(raw_value, int):
            return False, f"default value must be an integer literal for type {field_type}, got {raw_value!r}"
        lo, hi = INTEGER_RANGES[field_type]
        if raw_value < lo or raw_value > hi:
            return False, f"default value {raw_value} out of range for {field_type} ({lo}..{hi})"
        return True, raw_value

    if field_type in ("float", "double"):
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
            return False, f"default value must be a numeric literal for type {field_type}, got {raw_value!r}"
        value = float(raw_value)
        if field_type == "float" and abs(value) > facts.FLOAT_MAX \
                and value != float("inf") and value != float("-inf"):
            return False, (f"default value {raw_value} out of range for float "
                           f"(max {facts.FLOAT_MAX!r})")
        return True, value

    if field_type in ("string", "bytes"):
        if not isinstance(raw_value, str):
            return False, f"default value must be a string literal for type {field_type}, got {raw_value!r}"
        return True, raw_value

    return False, f"default values are not supported for field type {field_type}"


class DefaultRef:
    """A bare name in a default value (an enum member), as written in the schema."""

    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return self.name

    def __eq__(self, other):
        return isinstance(other, DefaultRef) and other.name == self.name

    def __hash__(self):
        return hash(self.name)


def _text_bytes(value):
    """Wire bytes of a string/bytes default (text is UTF-8; a bytes default is raw)."""
    return value if isinstance(value, (bytes, bytearray)) else value.encode("utf-8")


def _element_capacity(field):
    """Byte capacity of one string/bytes element of *field*."""
    if field.is_array:
        return field.element_size
    return field.size_option if field.size_option is not None else field.max_size


def _coerce_element_default(field, raw, path):
    """Check one default value against the element type of *field*.

    Returns ``(True, canonical)`` or ``(False, message)``. Canonical values: the enum
    member name (str) for enums, str (text) or bytes for string/bytes, bool/int/float
    for scalars, and ``{field_name: canonical}`` (in schema field order) for structs.
    """
    if field.is_enum:
        name = getattr(raw, "name", None)
        if not isinstance(name, str):
            return False, f"default of {path} must be a member of enum {field.field_type}, got {raw!r}"
        if "." in name:
            prefix, member = name.rsplit(".", 1)
            if prefix.split(".")[-1] == field.field_type:
                name = member
        if field.type_ref is None or name not in field.type_ref.data:
            return False, f"default value '{name}' is not a member of enum {field.field_type}"
        return True, name

    if field.field_type in ("string", "bytes"):
        if field.field_type == "bytes" and isinstance(raw, list):
            if not all(isinstance(b, int) and not isinstance(b, bool) and 0 <= b <= 255 for b in raw):
                return False, f"default of {path} must be a list of byte values (0..255)"
            value = bytes(raw)
        elif isinstance(raw, str):
            value = raw
        else:
            return False, f"default of {path} must be a string literal, got {raw!r}"
        limit = _element_capacity(field)
        size = len(_text_bytes(value))
        if limit is not None and size > limit:
            if field.is_array:
                limit_name = "element size"
            else:
                limit_name = "size" if field.size_option is not None else "max_size"
            return False, f"default value of {path} ({size} bytes) exceeds {limit_name}={limit}"
        return True, value

    if field.is_default_type:
        if isinstance(raw, DefaultRef):
            return False, f"unknown name '{raw.name}' in the default of {path}"
        ok, result = _coerce_scalar_default(field.field_type, raw)
        if not ok:
            return False, f"{path}: {result}"
        return True, result

    nested = field.type_ref
    if not isinstance(raw, dict):
        return False, (f"default of {path} must be a struct value such as "
                       f"{{ name: value }}, got {raw!r}")
    canonical = {}
    for key, value in raw.items():
        nested_field = nested.fields.get(key) if nested is not None else None
        if nested_field is None:
            names = ", ".join(nested.fields) if nested is not None else ""
            in_oneof = nested is not None and any(key in o.fields for o in nested.oneofs.values())
            why = "oneof variants cannot have defaults" if in_oneof else f"fields: {names}"
            return False, f"{field.field_type} has no field '{key}' ({why})"
        ok, result = coerce_field_default(nested_field, value, f"{path}.{key}")
        if not ok:
            return False, result
        canonical[key] = result
    # Keep the struct's own field order, so equal defaults always compare (and hash) equal.
    return True, {k: canonical[k] for k in nested.fields if k in canonical}


def coerce_field_default(field, raw, path):
    """Check a field's default (scalar, array or struct value) against its type."""
    if field.is_array:
        if not isinstance(raw, list):
            return False, f"default of array {path} must be an array literal such as [1, 2, 3], got {raw!r}"
        capacity = field.size_option if field.size_option is not None else field.max_size
        if len(raw) > capacity:
            return False, f"default of {path} has {len(raw)} elements but the array holds {capacity}"
        values = []
        for index, item in enumerate(raw):
            ok, result = _coerce_element_default(field, item, f"{path}[{index}]")
            if not ok:
                return False, result
            values.append(result)
        return True, values
    return _coerce_element_default(field, raw, path)


def _element_wire_size(field):
    """Wire size of one element of array *field*."""
    if field.field_type in ("string", "bytes"):
        return field.element_size
    if field.is_enum:
        return 1
    if field.is_default_type:
        return struct.calcsize("<" + wire_struct_format[field.field_type])
    return field.type_ref.size


def _encode_element(field, value):
    """Wire bytes of one (canonical) element value of *field*."""
    if field.is_enum:
        return struct.pack("<B", field.type_ref.data[value][0])
    if field.field_type in ("string", "bytes"):
        data = _text_bytes(value)
        if field.is_array or field.size_option is not None:
            capacity = _element_capacity(field)
            return data.ljust(capacity, b"\x00")[:capacity]
        count_fmt = "<H" if _prefix_bytes(field.max_size) == 2 else "<B"
        return struct.pack(count_fmt, len(data)) + data.ljust(field.max_size, b"\x00")
    if field.is_default_type:
        return struct.pack("<" + wire_struct_format[field.field_type], value)
    return _message_value_bytes(field.type_ref, value)


def _encode_field_value(field, value):
    """Wire bytes (fixed, MAX_SIZE layout) of *field* holding the canonical *value*."""
    if not field.is_array:
        return _encode_element(field, value)
    # Slots the default does not list (the rest of a fixed array, the unused capacity of
    # a vector) hold the element type's own default.
    parts = [_encode_element(field, v) for v in value]
    capacity = field.size_option if field.size_option is not None else field.max_size
    unused = _element_default_bytes(field) * (capacity - len(value))
    if field.size_option is not None:
        return b"".join(parts) + unused
    count_fmt = "<H" if _prefix_bytes(field.max_size) == 2 else "<B"
    return struct.pack(count_fmt, len(value)) + b"".join(parts) + unused


def _element_default_bytes(field):
    """Wire bytes of one array slot of *field* that holds no listed value: the element
    struct's defaults for an array of structs, zero otherwise."""
    if not field.is_default_type and not field.is_enum and field.type_ref is not None:
        return field.type_ref.default_bytes or b"\x00" * field.type_ref.size
    return b"\x00" * _element_wire_size(field)


def _field_default_bytes(field):
    """Return the little-endian wire-format bytes for `field` when unset.

    This is the schema default's byte pattern if one was declared, otherwise the field's
    zero bytes (or, for a struct-typed field, the nested type's own defaults).
    """
    if field.default is not None:
        return _encode_field_value(field, field.default)

    if field.is_array:
        # Every slot starts at the element's default (struct elements: the struct's own
        # defaults); a vector also starts empty.
        return _encode_field_value(field, [])

    if not field.is_default_type and not field.is_enum:
        # Message-typed field without a default of its own: the nested message's own
        # default_bytes, so a nested type's internal schema defaults still apply.
        nested = field.type_ref
        if nested is not None and getattr(nested, "default_bytes", b""):
            return nested.default_bytes

    return b"\x00" * field.size


def _message_value_bytes(msg, overrides):
    """Wire bytes of *msg* at its defaults, with the fields in *overrides* set."""
    parts = []
    for name, field in msg.fields.items():
        if name in overrides:
            parts.append(_encode_field_value(field, overrides[name]))
        else:
            parts.append(_field_default_bytes(field))
    parts.append(_oneofs_default_bytes(msg))
    return b"".join(parts)


def _oneofs_default_bytes(msg):
    parts = []
    for oneof in msg.oneofs.values():
        # Defaults are rejected on oneof variants, so an unset oneof is all-zero: the
        # "no variant selected" wire representation.
        length_prefix = 2 if oneof.variable else 0
        if oneof.auto_discriminator:
            disc_width = 2 if oneof.discriminator_type == "msgid" else 1
        else:
            disc_width = 0
        parts.append(b"\x00" * (length_prefix + disc_width + oneof.size))
    return b"".join(parts)


def _compute_message_default_bytes(msg):
    """Concatenate the default-initialized wire bytes for every field/oneof in
    `msg`, in wire order (fields, then oneofs) -- see Message.default_bytes.
    """
    parts = []
    for field in msg.fields.values():
        parts.append(_field_default_bytes(field))

    parts.append(_oneofs_default_bytes(msg))
    return b"".join(parts)


# Output languages as (key, display name). The key names the CLI flags
# (--build-<key>, --<key>-path) and the default output subdirectory. The order
# picks the default directory for the generation hash (get_hash_file_path).

class _Documented:
    """Documentation attached to a declaration (message, enum, field, oneof).

    Comment ownership rules (see docs: "Comments and documentation"):

    * ``leading_comments``  -- own-line comments that directly precede the
      declaration (no other declaration or statement in between).
    * ``trailing_comments`` -- comments on the same line *after* the
      declaration (``uint32 x = 1;  // note``).  For a message/enum/oneof, a
      comment on the same line as the opening ``{`` also counts.
    * ``comments`` -- what generators emit as the declaration's documentation:
      the leading comments followed by the trailing comments.
    """

    def _init_docs(self, comments):
        self.line = None          # source line, set by parse()
        self.source_file = None   # schema file, set by the owning package/message
        self.leading_comments = list(comments)
        self.trailing_comments = []
        self.comments = list(comments)

    def add_trailing_comment(self, text):
        self.trailing_comments.append(text)
        self.comments.append(text)


class _EntryDocs(_Documented):
    """Docs holder for one enum entry (shares its lists with Enum.data/entry_trailing_comments)."""

    def __init__(self, comments):
        self._init_docs(comments)


class Enum(_Documented):
    def __init__(self, package, comments):
        self.name = None
        self.data = {}
        self.size = 1
        self._init_docs(comments)
        # Per-entry trailing (same-line) comments; entries' combined docs
        # (leading + trailing) live in the second item of data[name].
        self.entry_trailing_comments = {}
        self.package = package
        self.is_enum = True
        self.source_file = None
        self.message = None  # Parent message name, or None for package-level enums
        # Enum-level wire-evolution: entries with value >= extensions_start are
        # extensions and must not affect the generation hash.
        self.extensions_start = None

    def validate(self, current_package, packages, debug=False):
        # Enums are stored in a single unsigned byte on the wire (self.size),
        # so every entry must fit 0..255 and map to a distinct value.
        seen = {}
        for key, (number, _docs) in self.data.items():
            if isinstance(number, bool) or not isinstance(number, int):
                print(f"{location(self)}Enum {self.name}: entry {key} has non-integer value {number!r}")
                return False
            lo, hi = facts.ENUM_VALUE_RANGE
            if number < lo or number > hi:
                print(f"{location(self)}Enum {self.name}: entry {key} = {number} is out of range "
                      f"(enums are stored in 1 byte: {lo}..{hi})")
                return False
            if number in seen:
                print(f"Enum {self.name}: entries {seen[number]} and {key} both have "
                      f"value {number}; enum values must be unique")
                return False
            seen[number] = key
        return True

    def __str__(self):
        output = ""
        for c in self.comments:
            output = output + c + "\n"

        output = output + f"Enum: {self.name}\n"

        for key, value in self.data.items():
            output = output + f"Key: {key}, Value: {value}" + "\n"
        return output


_MESSAGE_OPTIONS = tuple(facts.MESSAGE_OPTIONS) + tuple(facts.MESSAGE_OPTION_ALIASES)
_ONEOF_OPTIONS = tuple(facts.ONEOF_OPTIONS)
_FIELD_OPTIONS = tuple(facts.FIELD_OPTIONS)
_SIZE_MIN, _SIZE_MAX = facts.SIZE_OPTION_RANGE


def _prefix_bytes(max_size):
    """Width of the length/count prefix of a [max_size=N] field."""
    return 2 if max_size > facts.ONE_BYTE_PREFIX_MAX else 1


def _did_you_mean(name, candidates):
    """Return a ' (did you mean 'x'?)' hint, or '' when nothing is close."""
    import difflib
    close = difflib.get_close_matches(str(name), candidates, n=1, cutoff=0.6)
    listing = ", ".join(candidates)
    if close:
        return f" (did you mean '{close[0]}'? valid options: {listing})"
    return f" (valid options: {listing})"


_field_option_base = facts.option_base_name


class Field(_Documented):
    def __init__(self, package, comments):
        self.name = None
        self.field_type = None
        self.is_default_type = False
        self.size = 0
        self.validated = False
        self._init_docs(comments)
        self.package = package  # Package where this field is defined
        # Package where the field's type is defined (for cross-package refs)
        self.type_package = None
        self.type_message = None  # Message name if type is a nested enum, else None
        self.is_enum = False
        self.flatten = False
        self.is_array = False
        self.size_option = None   # Fixed size using [size=X]
        self.max_size = None      # Variable size using [max_size=X]
        # Element size for repeated string arrays [element_size=X]
        self.element_size = None
        # Source-level field number (.sf "= N" suffix). Must be 1..N sequential
        # within its scope (parent message's non-oneof fields, or each oneof
        # independently). Does NOT affect wire layout — wire order follows
        # source declaration order, which the validator pins to == number order.
        self.number = None
        # True if this field is in the trailing extensions block
        # (number >= message.extensions_start). Set during Message.validate.
        self.is_extension = False
        # Schema default from [default = ...]. Canonical form: bool/int/float
        # for those field types, decoded str text for string/bytes, the enum
        # *member name* (str) for enums. None means no default was declared.
        self.default = None
        # Resolved numeric value of an enum default (set only when is_enum is
        # True and self.default is not None). Used by generators that store
        # enum fields as raw integers, and by _field_default_bytes.
        self.default_numeric = None
        # The resolved Enum or Message object this field's type points to
        # (set during validate()). Used to validate enum default names and to
        # recurse into a nested message type's own default_bytes.
        self.type_ref = None

    def validate(self, current_package, packages, debug=False, current_message=None):

        global current_error_field
        current_error_field = self.name
        if not self.validated:
            # Check for nested enum in the current message first (unqualified name only)
            if (current_message and '.' not in self.field_type
                    and self.field_type in current_message.enums):
                nested_enum = current_message.enums[self.field_type]
                if not nested_enum.validate(current_package, packages, debug):
                    return False
                self.is_enum = True
                self.type_message = current_message.name
                self.validated = True
                self.type_ref = nested_enum
                base_size = nested_enum.size
            else:
                # Handle fully-qualified type names like "pkg_name.TypeName"
                bare_type = self.field_type
                qualified_pkg = None
                if '.' in self.field_type:
                    parts = self.field_type.split('.', 1)
                    qualified_pkg = parts[0]
                    bare_type = parts[1]

                visible = [current_package.name] + [
                    name for name in package_imports.get(current_package.name, [])
                    if name != current_package.name]
                if qualified_pkg:
                    # Qualified name: search only in the named package, which
                    # must be this package or one it imports directly.
                    ret = None
                    source_package = None
                    if qualified_pkg in packages and qualified_pkg not in visible:
                        print(f"Field {self.name}: type '{self.field_type}' refers to package "
                              f"'{qualified_pkg}', which is not imported by package "
                              f"'{current_package.name}'")
                        return False
                    if qualified_pkg in packages:
                        ret = packages[qualified_pkg].find_field_type(bare_type)
                        if ret:
                            source_package = packages[qualified_pkg]
                else:
                    # A type in the current package always wins; otherwise the
                    # name must resolve in exactly one directly imported package.
                    ret = current_package.find_field_type(self.field_type)
                    source_package = current_package

                    if not ret:
                        found = []
                        for pkg_name in visible[1:]:
                            pkg = packages.get(pkg_name)
                            hit = pkg.find_field_type(self.field_type) if pkg else None
                            if hit:
                                found.append((pkg, hit))
                        if len(found) > 1:
                            names = ", ".join(pkg.name for pkg, _ in found)
                            print(f"Field {self.name}: type '{self.field_type}' is ambiguous in "
                                  f"package '{current_package.name}' (defined in: {names}); "
                                  f"qualify it, e.g. '{found[0][0].name}.{self.field_type}'")
                            return False
                        if found:
                            source_package, ret = found[0]
                        elif any(pkg.find_field_type(self.field_type)
                                 for pkg in packages.values()):
                            print(f"Field {self.name}: type '{self.field_type}' is defined in a "
                                  f"package that '{current_package.name}' does not import")
                            return False

                if ret:
                    # Validate the type in the context of the package that owns
                    # it, never the referencing package: names inside it must
                    # resolve against its own scope.
                    if ret.validate(source_package, packages, debug):
                        self.is_enum = ret.is_enum
                        self.validated = True
                        base_size = ret.size
                        self.type_ref = ret
                        # Track which package the type comes from
                        self.type_package = source_package.name
                        # Normalize field_type to the bare name (strip package qualifier)
                        self.field_type = bare_type
                    else:
                        print(
                            f"Failed to validate Field: {self.name} of Type: {self.field_type} in Package: {current_package.name}")
                        return False
                else:
                    print(
                        f"Failed to find Field: {self.name} of Type: {self.field_type} in Package: {current_package.name}")
                    return False
        else:
            base_size = self.size

        if self.size_option is not None and self.max_size is not None:
            print(f"Field {self.name}: 'size' (fixed) and 'max_size' (variable) are "
                  f"mutually exclusive; use one")
            return False
        if self.element_size is not None and not (
                self.is_array and self.field_type in ("string", "bytes")):
            print(f"Field {self.name}: 'element_size' only applies to repeated "
                  f"string/bytes fields")
            return False

        # Calculate size for arrays and strings
        if self.is_array:
            if self.field_type in ("string", "bytes"):
                # String arrays need both array size AND individual element size
                if self.element_size is None:
                    print(
                        f"String array field {self.name} missing required element_size option")
                    return False

                if self.size_option is not None:
                    # Fixed string array: size_option strings, each element_size bytes
                    self.size = self.size_option * self.element_size
                elif self.max_size is not None:
                    # Variable string array: count bytes (1 or 2) + max_size strings of element_size bytes each
                    count_bytes = _prefix_bytes(self.max_size)
                    self.size = count_bytes + \
                        (self.max_size * self.element_size)
                else:
                    print(
                        f"String array field {self.name} missing required size or max_size option")
                    return False
            else:
                # Non-string arrays
                if self.size_option is not None:
                    # Fixed array: always full, no count byte needed
                    self.size = base_size * self.size_option
                elif self.max_size is not None:
                    # Variable array: count bytes (1 or 2) + max space
                    count_bytes = _prefix_bytes(self.max_size)
                    self.size = count_bytes + (base_size * self.max_size)
                else:
                    print(
                        f"Array field {self.name} missing required size or max_size option")
                    return False
        elif self.field_type in ("string", "bytes"):
            if self.size_option is not None:
                # Fixed string: exactly size_option characters
                self.size = self.size_option
            elif self.max_size is not None:
                # Variable string: length bytes (1 or 2) + max characters
                length_bytes = _prefix_bytes(self.max_size)
                self.size = length_bytes + self.max_size
            else:
                print(
                    f"String field {self.name} missing required size or max_size option")
                return False
        else:
            self.size = base_size

        # Validate [default = ...], if declared. Wire size/layout above is
        # already final and unaffected by this -- defaults never change
        # self.size.
        if self.default is not None:
            ok, result = coerce_field_default(self, self.default, self.name)
            if not ok:
                print(f"{location(self)}Field {self.name}: {result}")
                return False
            self.default = result
            if self.is_enum:
                if self.is_array:
                    self.default_numeric = [self.type_ref.data[name][0] for name in result]
                else:
                    self.default_numeric = self.type_ref.data[result][0]

        # Debug output - only show when debug flag is enabled
        if debug:
            array_info = ""
            if self.is_array:
                if self.field_type in ("string", "bytes"):
                    # String arrays show both array size and individual element size
                    if self.size_option is not None:
                        array_info = f", fixed_string_array size={self.size_option}, element_size={self.element_size}"
                    elif self.max_size is not None:
                        array_info = f", bounded_string_array max_size={self.max_size}, element_size={self.element_size}"
                else:
                    # Regular arrays
                    if self.size_option is not None:
                        array_info = f", fixed_array size={self.size_option}"
                    elif self.max_size is not None:
                        array_info = f", bounded_array max_size={self.max_size}"
            elif self.field_type in ("string", "bytes"):
                # Regular strings
                if self.size_option is not None:
                    array_info = f", fixed_string size={self.size_option}"
                elif self.max_size is not None:
                    array_info = f", variable_string max_size={self.max_size}"
            print(
                f"  Field {self.name}: type={self.field_type}, is_array={self.is_array}{array_info}, calculated_size={self.size}")

        return True

    def __str__(self):
        output = ""
        for c in self.comments:
            output = output + c + "\n"
        array_info = ""
        if self.is_array:
            if self.size_option is not None:
                array_info = f", Array[size={self.size_option}]"
            elif self.max_size is not None:
                array_info = f", Array[max_size={self.max_size}]"
            else:
                array_info = ", Array[no size specified]"
        elif self.field_type in ("string", "bytes"):
            if self.size_option is not None:
                array_info = f", String[size={self.size_option}]"
            elif self.max_size is not None:
                array_info = f", String[max_size={self.max_size}]"
        output = output + \
            f"Field: {self.name}, Type:{self.field_type}, Size:{self.size}{array_info}"
        return output


class OneOf(_Documented):
    """Represents a oneof (union) construct in a message.

    Discriminator modes:
    - "auto" (default): Use msgid if all fields are messages with msgid, otherwise use field_order
    - "msgid": Force use of message IDs as discriminator (error if any field lacks msgid)
    - "field_order": Force use of field order (1-based index) as discriminator
    - "none": No discriminator generated
    """

    def __init__(self, package, comments):
        self.name = None
        # Fields within this oneof (preserves insertion order in Python 3.7+)
        self.fields = {}
        self.field_order = []  # List of field names in declaration order
        self.size = 0  # Size of the largest field (including extension fields)
        # Size of the largest *base* (non-extension) field.  Equal to self.size
        # when there are no extensions in this oneof.
        self.base_size = 0
        self.validated = False
        self._init_docs(comments)
        self.package = package
        self.discriminator_mode = "auto"  # "auto", "msgid", "field_order", "none"
        # True if using msgid, False if using field_order, None if none
        self.auto_discriminator = None
        self.discriminator_type = None  # "msgid" or "field_order" after validation
        # Wire-evolution: field number at which the trailing extension block
        # starts inside this oneof.  Fields with .number >= extensions_start
        # are extension variants; they are excluded from magic computation and
        # from base_size.  None means no extension variants (all base).
        self.extensions_start = None
        # Internal parse-time flag: set True when a '// Extension::' comment
        # is encountered; cleared after the next field's number is captured.
        self._pending_extensions = False
        # Maximum size override: forces the union wire allocation to this value.
        # Allows reserving space for future variants without changing current sizes.
        self.max_size_override = None
        # Minimum serialized payload size for variable oneofs.
        # When set, the variable-length payload is zero-padded to at least this many bytes.
        # Useful for wire-compatibility: receivers compiled against older protocol versions
        # (when oneof.size was smaller) can still deserialize messages from newer senders.
        self.min_size_override = None
        # Variable oneof: if True, wire format is [disc][uint16 len][variant bytes].
        # Only valid when the parent message is also variable.
        self.variable = False
        # Pre-computed variant info for code generation: [(disc_value, field_name, field_size), ...]
        self.variant_info = []
        # Parallel to variant_info: per-variant (base_size, default_bytes) used
        # for trimmed-union wire evolution (short reads / schema defaults).
        self.variant_extra = []

    def variant_min_wire(self, index):
        """Smallest accepted trimmed-union payload length for variant `index`."""
        return max(self.variant_extra[index][0], self.min_size_override or 0)

    def variant_max_wire(self, index):
        """Trimmed-union payload length written for variant `index`."""
        return max(self.variant_info[index][2], self.min_size_override or 0)

    def min_wire_size(self):
        """Smallest valid trimmed-union payload length across all variants."""
        if not self.variant_extra:
            return self.size
        return min(self.variant_min_wire(i) for i in range(len(self.variant_extra)))

    def validate(self, current_package, packages, debug=False, current_message=None):
        """Validate all fields in the oneof and determine size."""
        if self.validated:
            return True

        # Field-number validation: each oneof has its own number space; fields
        # must be 1..M sequentially in declaration order.
        msg_label = (current_message.name + ".") if current_message else ""
        for idx, (fname, fval) in enumerate(self.fields.items(), start=1):
            if fval.number is None:
                print(
                    f"Field '{fname}' in OneOf {msg_label}{self.name}: "
                    f"missing field number (expected '= {idx}').")
                return False
            if fval.number != idx:
                print(
                    f"Field '{fname}' in OneOf {msg_label}{self.name}: has number "
                    f"{fval.number} but must be {idx} "
                    f"(oneof fields must be numbered 1..M in declaration order).")
                return False

        # Wire-evolution: validate and apply extensions_start if set.
        if self.extensions_start is not None:
            field_numbers = [f.number for f in self.fields.values()]
            if self.extensions_start not in field_numbers:
                print(
                    f"extensions_start = {self.extensions_start} in oneof "
                    f"{msg_label}{self.name} must equal the field number of an "
                    f"existing variant (have {field_numbers}).")
                return False
            if self.extensions_start < facts.EXTENSIONS_START_MIN:
                print(
                    f"extensions_start in oneof {msg_label}{self.name} must be "
                    f">= {facts.EXTENSIONS_START_MIN} (at least one base variant required).")
                return False
            for fval in self.fields.values():
                fval.is_extension = (fval.number >= self.extensions_start)

        if not self.fields:
            print(f"Error: oneof '{msg_label}{self.name}' has no variants "
                  f"(an empty union is invalid C and has no wire representation)")
            return False

        if (self.max_size_override is not None and self.min_size_override is not None
                and self.min_size_override > self.max_size_override):
            print(f"Error: oneof '{msg_label}{self.name}' has min_size={self.min_size_override} "
                  f"greater than max_size={self.max_size_override}")
            return False

        # Validate each field and track the largest size
        max_size = 0
        max_base_size = 0
        all_have_msg_id = True

        for key, field in self.fields.items():
            if not field.validate(current_package, packages, debug, current_message=current_message):
                print(f"Failed to validate field {key} in oneof {self.name}")
                return False
            if field.default is not None:
                print(
                    f"Field '{key}' in OneOf {self.name}: a default value is not supported on oneof variants")
                return False
            max_size = max(max_size, field.size)
            if not getattr(field, 'is_extension', False):
                max_base_size = max(max_base_size, field.size)

            # Check if this field's type has a message ID
            if not field.is_default_type and not field.is_enum:
                # The field was already resolved (in the right package) by
                # Field.validate; never re-look it up by bare name.
                field_type = field.type_ref

                if field_type and hasattr(field_type, 'id') and field_type.id is not None:
                    # This message type has an ID
                    pass
                else:
                    all_have_msg_id = False
            else:
                # Primitive types or enums don't have message IDs
                all_have_msg_id = False

        self.size = max_size
        # base_size is the size of the largest non-extension variant.  When
        # there are no extension variants (extensions_start is None), every
        # variant is a base variant so base_size == size.
        self.base_size = max_base_size if self.extensions_start is not None else max_size

        # Determine discriminator type based on mode
        if self.discriminator_mode == "none":
            self.auto_discriminator = None
            self.discriminator_type = None
        elif self.discriminator_mode == "msgid":
            if not all_have_msg_id:
                print(
                    f"Error: oneof '{self.name}' has discriminator=msgid but not all fields are messages with msgid")
                return False
            self.auto_discriminator = True
            self.discriminator_type = "msgid"
        elif self.discriminator_mode == "field_order":
            self.auto_discriminator = True  # True means discriminator is present
            self.discriminator_type = "field_order"
        else:  # "auto" - default behavior
            if all_have_msg_id and len(self.fields) > 0:
                self.auto_discriminator = True
                self.discriminator_type = "msgid"
            elif len(self.fields) > 0:
                # Fallback to field_order
                self.auto_discriminator = True
                self.discriminator_type = "field_order"
            else:
                self.auto_discriminator = None
                self.discriminator_type = None

        # Apply max_size_override if specified
        if self.max_size_override is not None:
            if self.max_size_override < self.size:
                print(f"Error: oneof '{self.name}' max_size={self.max_size_override} is smaller than "
                      f"the computed max variant size {self.size}. max_size must be >= largest variant.")
                return False
            self.size = self.max_size_override
            if self.extensions_start is None:
                self.base_size = self.max_size_override

        # Validate min_size_override if specified
        if self.min_size_override is not None:
            if not self.variable:
                # For fixed oneofs: min_size grows the union buffer if the current size is smaller,
                # mirroring max_size behaviour as a lower bound.
                if self.min_size_override > self.size:
                    self.size = self.min_size_override
                    if self.extensions_start is None:
                        self.base_size = self.min_size_override
                # If current size already >= min_size, this is a no-op — no warning needed.
            else:
                # For variable oneofs: min_size pads the wire payload but cannot exceed the buffer.
                if self.min_size_override > self.size:
                    print(f"Error: oneof '{self.name}' min_size={self.min_size_override} exceeds the "
                          f"union buffer size {self.size}. min_size must be <= oneof size (use max_size "
                          f"to increase union buffer size first).")
                    return False

        # Validate variable oneof flag
        if self.variable:
            if current_message is not None and not current_message.variable:
                print(f"Error: oneof '{self.name}' has variable=true but parent message "
                      f"'{current_message.name}' is not marked as variable. "
                      f"Add the [variable] attribute to the message.")
                return False

        # Pre-compute discriminator values for each variant (used by code generators)
        self.variant_info = []
        self.variant_extra = []
        for field_name, field in self.fields.items():
            if self.discriminator_type is not None:
                disc_val = self.get_field_discriminator_value(field_name, current_package, packages)
            else:
                disc_val = 0
            self.variant_info.append((disc_val, field_name, field.size))
            nested = None if (field.is_default_type or field.is_enum) else field.type_ref
            if nested is not None and getattr(nested, "base_size", 0):
                base = min(nested.base_size, field.size)
                default_bytes = getattr(nested, "default_bytes", b"")
            else:
                base = field.size
                default_bytes = b""
            if len(default_bytes) != field.size or not any(default_bytes):
                default_bytes = b""
            self.variant_extra.append((base, default_bytes))

        if self.discriminator_type is not None:
            seen_disc = {}
            for disc_val, field_name, _size in self.variant_info:
                if disc_val in seen_disc:
                    print(f"Error: oneof '{msg_label}{self.name}': variants "
                          f"'{seen_disc[disc_val]}' and '{field_name}' have the same "
                          f"discriminator value {disc_val}, so a receiver cannot tell "
                          f"them apart. Use distinct message types, or "
                          f"[discriminator = field_order]")
                    return False
                seen_disc[disc_val] = field_name

        self.validated = True
        return True

    def get_field_discriminator_value(self, field_name, current_package, packages):
        """Get the discriminator value for a field based on discriminator_type.

        Returns:
            int: The discriminator value (msgid or 1-based field order index)
        """
        if self.discriminator_type == "msgid":
            field_type = self.fields[field_name].type_ref
            return field_type.id if field_type is not None and field_type.id is not None else 0
        elif self.discriminator_type == "field_order":
            # 1-based index
            return self.field_order.index(field_name) + 1
        return 0

    def __str__(self):
        output = f"OneOf: {self.name}, Size: {self.size}, Discriminator: {self.discriminator_type}\n"
        for key, value in self.fields.items():
            output += "  " + value.__str__() + "\n"
        return output


class Message(_Documented):
    def __init__(self, package, comments):
        self.id = None
        self.size = 0
        self.name = None
        self.fields = {}
        self.oneofs = {}  # Dictionary of oneof constructs
        self.enums = {}  # Nested enum definitions (message-scoped)
        self.validated = False
        self._init_docs(comments)
        self.package = package
        self.is_enum = False
        self.magic_bytes = None  # Magic numbers for checksum (byte1, byte2)
        self.magic_bytes_override = None  # User-specified magic bytes (option magic_bytes)
        # [legacy_name = Old]: the name this type had before a rename. Messages that embed it
        # compute their magic bytes from this name instead (see checksum_name).
        self.legacy_name = None
        self.variable = False  # Variable length message encoding
        self.discriminator_mode = None  # Optional message-level discriminator override
        # True if this message is an envelope/container for other messages
        self.is_envelope = False
        self.source_file = None
        # Wire-evolution: field number at which the trailing extension block
        # starts. Fields with .number >= extensions_start are extensions and
        # form a contiguous trailing block. None == no extensions (legacy).
        self.extensions_start = None
        # Computed during validate(): byte size of the non-extension portion
        # of the encoded message (== self.size when extensions_start is None).
        self.base_size = 0
        # Computed during validate(): the wire-format bytes of this message
        # with schema [default = ...] values applied to unset fields, and
        # zero bytes everywhere else (fields with no default, oneofs). Used
        # by generators as the pad/pre-fill source for decode/construction so
        # missing trailing bytes resolve to the schema default instead of
        # zero. Byte-identical to an all-zero buffer of length self.size when
        # no field in this message (or its nested message fields) has a
        # default -- i.e. a no-op for schemas that don't use this feature.
        self.default_bytes = b""

    def validate(self, current_package, packages, debug=False):
        if self.validated:
            return True

        global current_error_message
        current_error_message = self.name

        # Field-number validation: non-oneof fields must be numbered 1..N
        # in declaration order. Numbers carry no wire-format meaning (wire
        # order follows declaration order); the rule pins source numbering to
        # match declaration order so the numbers are useful as a stable,
        # human-readable identifier (and so `extensions_start = N` is
        # unambiguous).
        for idx, (fname, fval) in enumerate(self.fields.items(), start=1):
            if fval.number is None:
                print(
                    f"Field '{fname}' in Message {self.name}: missing field number "
                    f"(expected '= {idx}').")
                return False
            if fval.number != idx:
                print(
                    f"Field '{fname}' in Message {self.name}: has number "
                    f"{fval.number} but must be {idx} "
                    f"(non-oneof fields must be numbered 1..N in declaration order).")
                return False

        # Wire-evolution: tag extension fields and validate extensions_start.
        # Extension semantics apply only to top-level message fields; oneof
        # fields are always treated as base.
        if self.extensions_start is not None:
            # Extension fields must form the trailing bytes of the wire payload,
            # but the wire order is all plain fields followed by all oneofs. A
            # message-level extensions_start combined with a oneof would place
            # extension bytes BEFORE the oneof, breaking the base-prefix CRC
            # split and cross-version interop. Use `option extensions_start`
            # inside the oneof instead to add extension variants.
            if self.oneofs:
                print(
                    f"Message {self.name}: a message-level 'extensions' block "
                    f"cannot be combined with oneof fields (extension fields would "
                    f"not be trailing on the wire). Put an 'extensions' block "
                    f"inside the oneof to add extension variants instead.")
                return False
            field_numbers = [f.number for f in self.fields.values()]
            if self.extensions_start not in field_numbers:
                print(
                    f"extensions_start = {self.extensions_start} in message "
                    f"{self.name} must equal the field number of an existing "
                    f"non-oneof field (have {field_numbers}).")
                return False
            for fval in self.fields.values():
                fval.is_extension = (fval.number >= self.extensions_start)

        # Validate regular fields
        for key, value in self.fields.items():
            if not value.validate(current_package, packages, debug, current_message=self):
                print(
                    f"{location(value)}Failed To validate Field: {key}, in Message {self.name}\n")
                return False
            self.size = self.size + value.size
            if not value.is_extension:
                self.base_size = self.base_size + value.size

        # Validate oneofs - they contribute their max size to the message
        if self.discriminator_mode is not None and len(self.oneofs) == 1:
            sole_oneof = next(iter(self.oneofs.values()))
            if sole_oneof.discriminator_mode == "auto":
                sole_oneof.discriminator_mode = self.discriminator_mode

        for key, oneof in self.oneofs.items():
            if not oneof.validate(current_package, packages, debug, current_message=self):
                print(
                    f"{location(oneof)}Failed To validate OneOf: {key}, in Message {self.name}\n")
                return False
            # Add oneof size (largest field size)
            # For variable oneof, add 2 bytes for the uint16 length prefix on the wire.
            length_prefix = 2 if oneof.variable else 0
            self.size = self.size + oneof.size + length_prefix
            # Use oneof.base_size so that extension variants within a oneof are
            # not counted as part of the base wire footprint.
            self.base_size = self.base_size + oneof.base_size + length_prefix
            # Discriminator is always a base field — it is present in every
            # frame regardless of which variant is active.
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    self.size = self.size + 2  # uint16_t for message ID
                    self.base_size = self.base_size + 2
                else:  # field_order
                    self.size = self.size + 1  # uint8_t for field order index
                    self.base_size = self.base_size + 1

        # Flatten collision detection: if a field is marked as flatten and is a message,
        # ensure none of the child field names collide with fields in this message.
        taken = {name: name for name in self.fields.keys()}
        # oneof members become sibling fields too (GraphQL emits them on the same type).
        for oneof in getattr(self, 'oneofs', {}).values():
            for member in getattr(oneof, 'fields', {}).keys():
                taken.setdefault(member, member)
        for key, value in self.fields.items():
            if getattr(value, 'flatten', False):
                # Only meaningful for non-default, non-enum message types
                if value.is_default_type or value.is_enum:
                    # Flatten has no effect on primitives/enums; skip
                    continue
                # Use the type resolved by Field.validate: it may live in an
                # imported package, not in current_package.
                child = value.type_ref
                if not child or getattr(child, 'is_enum', False) or not hasattr(child, 'fields'):
                    # Unknown or non-message type; skip
                    continue
                for ck in child.fields.keys():
                    if ck in taken:
                        other = taken[ck]
                        what = (f"existing field '{ck}'" if other == ck
                                else f"field '{other}.{ck}' (also flattened)")
                        print(
                            f"Flatten collision in Message {self.name}: field '{key}.{ck}' collides with {what}.")
                        return False
                    taken[ck] = f"{key}"

        # Array validation
        for key, value in self.fields.items():
            if value.is_array:
                # All arrays must have size or max_size specified
                if value.size_option is None and value.max_size is None:
                    print(
                        f"Array field {key} in Message {self.name}: must specify size or max_size option")
                    return False
            elif value.field_type in ("string", "bytes"):
                # Strings must have size or max_size specified
                if value.size_option is None and value.max_size is None:
                    print(
                        f"String field {key} in Message {self.name}: must specify size or max_size option")
                    return False
            elif value.max_size is not None or value.size_option is not None or value.element_size is not None:
                print(
                    f"Field {key} in Message {self.name}: size/max_size/element_size options can only be used with repeated fields or strings")
                return False

        # Envelope message validation
        if self.is_envelope:
            # Envelope messages must have exactly one oneof field
            if len(self.oneofs) != 1:
                print(
                    f"Envelope message {self.name}: must have exactly one oneof field (found {len(self.oneofs)})")
                return False

            # Get the single oneof
            oneof_name = list(self.oneofs.keys())[0]
            oneof = self.oneofs[oneof_name]

            # All fields in the oneof must be message types (not primitives or enums)
            for field_name, field in oneof.fields.items():
                if field.is_default_type:
                    print(
                        f"Envelope message {self.name}: oneof field '{field_name}' must be a message type, not a primitive")
                    return False
                if field.is_enum:
                    print(
                        f"Envelope message {self.name}: oneof field '{field_name}' must be a message type, not an enum")
                    return False

            # If discriminator mode is "msgid" (explicit or auto-determined), all messages must have msgid
            # Note: oneof.validate() is called before message.validate(), so discriminator_type is set
            if oneof.discriminator_type == "msgid":
                for field_name, field in oneof.fields.items():
                    # Find the message type and verify it has a message ID
                    field_type = current_package.find_field_type(
                        field.field_type)
                    if not field_type:
                        for pkg_name, pkg in packages.items():
                            field_type = pkg.find_field_type(field.field_type)
                            if field_type:
                                break

                    if not field_type or not hasattr(field_type, 'id') or field_type.id is None:
                        print(
                            f"Envelope message {self.name}: oneof field '{field_name}' type '{field.field_type}' must have a message ID (message Name @ID) when using msgid discriminator")
                        return False

        self.validated = True

        # Calculate magic numbers for this message (skip if user hardcoded them)
        if self.magic_bytes_override is not None:
            self.magic_bytes = self.magic_bytes_override
        else:
            self.magic_bytes = calculate_magic_numbers(self)

        # Calculate minimum size for variable messages
        # min_size is the size when all variable-length fields are at their minimum.
        # Extension fields contribute nothing: an older (extension-unaware) sender
        # omits them entirely, so the smallest valid payload is base fields only.
        if self.variable:
            self.min_size = 0
            for key, value in self.fields.items():
                if value.is_extension:
                    continue
                if value.is_array and value.max_size is not None:
                    # Bounded array: only the count bytes (1 or 2, no data when empty)
                    count_bytes = _prefix_bytes(value.max_size)
                    self.min_size += count_bytes
                elif value.field_type in ("string", "bytes") and value.max_size is not None:
                    # Variable string: only the length bytes (1 or 2, no data when empty)
                    length_bytes = _prefix_bytes(value.max_size)
                    self.min_size += length_bytes
                else:
                    # Fixed-size fields use their full size
                    self.min_size += value.size
            # Oneofs: discriminator + union payload (or length-prefix + 0 bytes for variable oneof)
            for key, oneof in self.oneofs.items():
                if oneof.auto_discriminator:
                    disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                    self.min_size += disc_bytes
                if oneof.variable:
                    self.min_size += 2  # uint16 length prefix; minimum payload is 0 bytes
                elif oneof.discriminator_type is not None:
                    # Trimmed union: smallest valid wire payload, not the largest variant
                    self.min_size += oneof.min_wire_size()
                else:
                    self.min_size += oneof.size
        else:
            self.min_size = self.size

        # Wire-format bytes for this message with schema defaults applied to
        # unset fields (see Field.default / _field_default_bytes). Computed
        # last, after all fields/oneofs are validated and sized, so any
        # nested message field's own default_bytes is already available.
        self.default_bytes = _compute_message_default_bytes(self)

        return True

    def __str__(self):
        output = ""
        for c in self.comments:
            output = output + c + "\n"
        if self.variable:
            output = output + \
                f"Message: {self.name}, Size: {self.size}, MinSize: {self.min_size}, ID: {self.id}, Variable: True\n"
        else:
            output = output + \
                f"Message: {self.name}, Size: {self.size}, ID: {self.id}\n"

        for key, value in self.fields.items():
            output = output + value.__str__() + "\n"

        for key, value in self.oneofs.items():
            output = output + value.__str__() + "\n"

        return output


class Const(_Documented):
    """A typed package constant (``const uint8 NAME_LEN = 16;``)."""

    def __init__(self, package, name, const_type, value, comments):
        self._init_docs(comments)
        self.package = package
        self.name = name
        self.const_type = const_type   # canonical primitive name, or "string"
        self.value = value


class Rpc(_Documented):
    """One ``rpc name(Request) -> Response;`` of a service. ``response`` None = ack only."""

    def __init__(self, package, name, request, response, comments):
        self._init_docs(comments)
        self.package = package
        self.name = name
        self.request = request
        self.response = response
        self.idempotent = False


class Service(_Documented):
    def __init__(self, package, name, comments):
        self._init_docs(comments)
        self.package = package
        self.name = name
        self.rpcs = {}


class Package:
    def __init__(self, name):
        self.name = name
        self.enums = {}
        self.messages = {}
        self.consts = {}
        self.services = {}
        self.package_id = None  # Package ID for extended message IDs (0-255)
        self.package_id_explicit = False
        # File-level documentation: own-line comments that precede the
        # ``package`` statement of a source file (license/overview headers).
        # Keyed by absolute source path; they document the file, not the first
        # declaration that happens to follow.
        self.file_docs = {}

    def add_file_docs(self, source_file, comments):
        if comments:
            self.file_docs.setdefault(source_file, []).extend(comments)

    def file_doc_blocks(self):
        """File-doc comment blocks in a layout-independent order.

        Sorted by file name (then path) so that the generated output does not
        depend on the order in which files were imported.
        """
        return [self.file_docs[path] for path in sorted(
            self.file_docs, key=lambda p: (os.path.basename(p), p))]

    def file_doc_lines(self):
        """Flattened :meth:`file_doc_blocks` (one list of comment strings)."""
        return [line for block in self.file_doc_blocks() for line in block]

    def validate_package(self, all_packages, debug=False):
        names = []
        for key, value in self.enums.items():
            if value.name in names:
                print(
                    f"Name collision with Enum and Message: {value.name} in Packaage {self.name}")
                return False
            names.append(value.name)
        for key, value in self.messages.items():
            if value.name in names:
                print(
                    f"Name collision with Enum and Message: {value.name} in Packaage {self.name}")
                return False
            names.append(value.name)

        # Validate package ID if specified
        if self.package_id is not None:
            lo, hi = facts.PKGID_RANGE
            if self.package_id < lo or self.package_id > hi:
                print(
                    f"Package ID {self.package_id} for package {self.name} out of range ({lo}-{hi})")
                return False

            # Note: We allow different packages to share the same package ID if one inherited
            # from the other through imports. The package_imports tracking handles this.
            # Only error if the same package NAME has different IDs (checked in validate_package_id).

        # Validate message IDs based on whether package has a package ID
        seen_msg_ids = {}
        for key, value in self.messages.items():
            if value.id is not None:
                if value.id in seen_msg_ids:
                    other = seen_msg_ids[value.id]
                    print(
                        f"Error: duplicate msgid {value.id} in package '{self.name}' used by messages '{other}' and '{value.name}'")
                    return False
                seen_msg_ids[value.id] = value.name

                if self.package_id is not None:
                    # With a package ID the wire id is (pkgid << 8) | msgid, so msgid is one byte
                    lo, hi = facts.MSGID_RANGE_WITH_PKGID
                    if value.id < lo or value.id > hi:
                        print(
                            f"Error: Message '{value.name}' in package '{self.name}' has msgid={value.id}")
                        print(
                            f"  When the package has an id (package {self.name} @{self.package_id};), all message IDs must be in range [{lo}, {hi}]")
                        return False
                else:
                    lo, hi = facts.MSGID_RANGE
                    if value.id < lo or value.id > hi:
                        print(
                            f"Error: Message '{value.name}' in package '{self.name}' has msgid={value.id}")
                        print(
                            f"  Without package ID, message IDs must be in range [{lo}, {hi}]")
                        return False

        for key, value in self.messages.items():
            if not value.validate(self, all_packages, debug):
                print(
                    f"{location(value)}Failed To validate Message: {key}, in Package {self.name}\n")
                return False

        return True

    def find_field_type(self, name):
        for key, value in self.enums.items():
            if value.name == name:
                return value

        for key, value in self.messages.items():
            if value.name == name:
                return value

    def sortedMessages(self):
        # Need to sort messages to ensure no out of order dependencies.
        return self.messages

    def __str__(self):
        output = "Package: " + self.name
        if self.package_id is not None:
            output += f" (ID: {self.package_id})"
        output += "\n"
        for key, value in self.enums.items():
            output = output + value.__str__() + "\n"
        for key, value in self.messages.items():
            output = output + value.__str__() + "\n"
        return output
