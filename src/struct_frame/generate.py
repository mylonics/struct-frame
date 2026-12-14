#!/usr/bin/env python3
"""struct-frame's compiler, re-exported under its historical name.

The implementation lives in ``struct_frame.compiler``, one module per concern:

* ``state``     the packages parsed so far and the import graph (cleared in place)
* ``model``     Package, Message, Field, Enum, OneOf, Const: validation, defaults, magic numbers
* ``parse``     reading schema files and their imports into the model
* ``validate``  cross-package checks and the wire hash
* ``languages`` output languages and paths
* ``outputs``   per-language file contents, umbrella headers, barrels, runtime copying
* ``catalog``   the editor catalog (sf_compile.json)
* ``cache``     the generation hash and manifest
* ``cli``       options, structframe.toml and main()

Every name below is the same object as in its module, so ``generate.packages`` is the live
parse state. Settings are read from ``compiler.state`` at call time: set
``struct_frame.compiler.state.ALLOW_RESERVED_PACKAGES`` / ``BOILERPLATE_ROOT`` there.
"""
# ruff: noqa: F401  (a re-export facade)

from struct_frame.compiler.state import (  # noqa: E501
    packages, processed_file, required_file, package_imports, pending_package_imports,
    file_to_package, reset_parse_state, ALLOW_RESERVED_PACKAGES, BOILERPLATE_ROOT,
)
from struct_frame.compiler.languages import (  # noqa: E501
    LANGUAGES, LANG_KEYS, LANG_NAMES, _LANG_ALIASES, enabled_languages,
    output_path, DEFAULT_PY_PACKAGE, PY_RUNTIME_MODULES,
)
from struct_frame.compiler.model import (  # noqa: E501
    location, current_error_field, current_error_message, default_types, type_codes, wire_struct_format,
    calculate_magic_numbers, _coerce_scalar_default, DefaultRef, _text_bytes, _element_capacity,
    _coerce_element_default, coerce_field_default, _element_wire_size, _encode_element, _encode_field_value,
    _element_default_bytes, _field_default_bytes, _message_value_bytes, _oneofs_default_bytes, _compute_message_default_bytes,
    _Documented, _EntryDocs, Enum, _MESSAGE_OPTIONS, _ONEOF_OPTIONS,
    _FIELD_OPTIONS, _prefix_bytes, _did_you_mean, _field_option_base, Field,
    OneOf, Message, Const, Rpc, Service,
    Package,
)
from struct_frame.compiler.cache import (  # noqa: E501
    HASH_FILENAME, MANIFEST_FILENAME, _manifest_key, _load_manifest, prune_stale_outputs,
    get_version, _GENERATOR_FINGERPRINT, _FINGERPRINT_SKIP_DIRS, _FINGERPRINT_EXTS, generator_fingerprint,
    _hash_line, _hash_enum_entries, compute_schema_hash, _field_signature, compute_documentation_hash,
    compute_generation_hash, expected_outputs_exist, get_hash_file_path, read_previous_hash, write_generation_hash,
)
from struct_frame.compiler.parse import (  # noqa: E501
    _LEGACY_MARKERS, _COMMENTS_RE, looks_like_legacy_syntax, _parse_native_file,
    parseFile, validate_package_id, apply_package_id_inheritance,
)
from struct_frame.compiler.validate import (  # noqa: E501
    RESERVED_PACKAGES, WIRE_HASH_CONST, compute_wire_hash, add_wire_hash_consts, validate_packages,
)
from struct_frame.compiler.outputs import (  # noqa: E501
    needs_extended_payload_types, _message_dependencies, dependency_ordered_messages, normalize_output_order, language_model,
    printPackages, topological_sort_packages, generateCFileStrings, UMBRELLA_BASENAME, _umbrella_c_header,
    _umbrella_cpp_header, generateTsFileStrings, generateJsFileStrings, _barrel, generatePyFileStrings,
    _py_package_init, check_python_package_names, generateCppFileStrings, generateRustFileStrings, rust_crate_files,
    generateCSharpFileStrings, _generateCSharpProjectFile, _GENERATION_ORDER, _SDK_DIRS, _BOILERPLATE_EXCLUDES,
    _SDK_LANGS, _generate_language, _write_file, write_if_changed, same_generated_content, _NEVER_COPY, _never_copy,
    copy_all_files, copy_sdk_files,
)
from struct_frame.compiler.catalog import (  # noqa: E501
    generate_lsp_file_strings,
)
from struct_frame.compiler.cli import (  # noqa: E501
    DEFAULT_OUT, CONFIG_FILENAME, _PATH_DESTS, ConfigError, _add_option,
    build_parser, _option_dests, load_config, _default_catalog_dir, resolve_args,
    parse_args, parser, SCHEMA_DIFF_COMMANDS, SCHEMA_TOOL_COMMANDS, main,
)
from struct_frame.language_facts import INTEGER_RANGES
from struct_frame import language_facts as facts

# Read-only alias kept for code that read the old module attribute.
from struct_frame.compiler.state import BOILERPLATE_ROOT as _BOILERPLATE_ROOT

if __name__ == '__main__':
    import sys
    sys.exit(main())
