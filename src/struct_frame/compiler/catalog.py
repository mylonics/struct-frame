"""The editor catalog (sf_compile.json) the VS Code extension reads."""

import os
import json
from struct_frame import pascal_case
from struct_frame import camel_to_snake_case

from struct_frame.compiler.state import package_imports, packages
from struct_frame.compiler.languages import DEFAULT_PY_PACKAGE
from struct_frame.compiler.outputs import topological_sort_packages

def generate_lsp_file_strings(catalog_path, build_flags=None, paths=None, name_overrides=None,
                              py_package=DEFAULT_PY_PACKAGE):
    """Generate a single JSON catalog file for language-server navigation.

    Produces one language-agnostic ``sf_compile.json`` that lists
    every message, nested message, and enum defined across all packages,
    together with the source ``.proto`` file, generated file path, and
    language-specific element name for each enabled language.

    Args:
        catalog_path: Directory where ``sf_compile.json`` will be written.
        build_flags:  dict {lang: bool}  e.g. {'c': True, 'cpp': False, ...}
        paths:        dict {lang: str}   absolute output directory for each language
        name_overrides: optional NameOverrides; element names follow them per language

    Returns:
        dict {filename: content}
    """
    if build_flags is None:
        build_flags = {}
    if paths is None:
        paths = {}

    abs_catalog = os.path.abspath(catalog_path)

    def _relpath(abs_file):
        """Return a forward-slash relative path from catalog_path to abs_file."""
        try:
            rel = os.path.relpath(abs_file, abs_catalog)
        except ValueError:
            # Different drives on Windows — fall back to absolute path
            rel = abs_file
        return rel.replace(os.sep, '/')

    def _pkg_generated_files(pkg_name):
        """Return {lang: relative_path} for package-level generated files."""
        result = {}
        if build_flags.get('c'):
            result['c'] = _relpath(os.path.join(os.path.abspath(paths['c']),
                                                f'{pkg_name}.structframe.h'))
        if build_flags.get('cpp'):
            result['cpp'] = _relpath(os.path.join(os.path.abspath(paths['cpp']),
                                                  f'{pkg_name}.structframe.hpp'))
        if build_flags.get('ts'):
            result['ts'] = _relpath(os.path.join(os.path.abspath(paths['ts']),
                                                 f'{pkg_name.replace("_", "-")}.structframe.ts'))
        if build_flags.get('js'):
            result['js'] = _relpath(os.path.join(os.path.abspath(paths['js']),
                                                 f'{pkg_name.replace("_", "-")}.structframe.js'))
        if build_flags.get('py'):
            result['py'] = _relpath(os.path.join(os.path.abspath(paths['py']),
                                                 py_package, f'{pkg_name}.py'))
        if build_flags.get('gql'):
            result['gql'] = _relpath(os.path.join(os.path.abspath(paths['gql']),
                                                  f'{pkg_name}.graphql'))
        if build_flags.get('rust'):
            result['rust'] = _relpath(os.path.join(os.path.abspath(paths['rust']),
                                                   f'{pkg_name}.structframe.rs'))
        return result

    def _ov(lang, pkg_name, *path):
        """Name of the declaration at *path* in *lang* (honours --name_overrides)."""
        if name_overrides is None:
            return path[-1]
        return name_overrides.rename(lang, pkg_name, path)

    def _lang_symbol_info(lang, pkg, symbol_name):
        """Return language-specific namespace, element, and qualified element."""
        pkg_name = pkg.name
        symbol_name = _ov(lang, pkg_name, symbol_name)
        pkg_pascal = pascal_case(pkg_name)

        if lang == 'c':
            element = f'{pkg_pascal}{symbol_name}'
            return None, element, element

        if lang == 'cpp':
            # C++ always uses structframe::<pkg_name> nested namespace
            namespace = f'structframe::{camel_to_snake_case(pkg_name)}'
            element = symbol_name
            return namespace, element, f'{namespace}::{element}'

        if lang in ('ts', 'js'):
            element = symbol_name
            return None, element, element

        if lang == 'gql':
            element = f'{pkg_pascal}{symbol_name}'
            return None, element, element

        if lang == 'py':
            namespace = f'{py_package}.{pkg_name}'
            element = symbol_name
            return namespace, element, f'{namespace}.{element}'

        if lang == 'rust':
            namespace = pkg_name
            element = symbol_name
            return namespace, element, f'{namespace}::{element}'

        if lang == 'csharp':
            namespace = f'StructFrame.{pkg_pascal}'
            element = symbol_name
            return namespace, element, f'{namespace}.{element}'

        return None, symbol_name, symbol_name

    def _generated_file_entries(pkg, symbol_name, base_generated_files):
        """Return {lang: {path, namespace, element, qualified_element}} catalog entries."""
        entries = {}
        for lang, rel_path in base_generated_files.items():
            namespace, element, qualified_element = _lang_symbol_info(
                lang, pkg, symbol_name)
            entries[lang] = {
                "path": rel_path,
                "namespace": namespace,
                "element": element,
                "qualified_element": qualified_element,
            }
        return entries

    def _type_headers(gen_files, pkg_name, type_name):
        """C and C++: one header per type — {pkg}/{TypeName}.h / .hpp."""
        for lang, ext in (('c', 'h'), ('cpp', 'hpp')):
            if build_flags.get(lang):
                gen_files[lang] = _relpath(os.path.join(
                    os.path.abspath(paths[lang]), pkg_name,
                    f'{_ov(lang, pkg_name, type_name)}.{ext}'))

    ordered = topological_sort_packages(packages, package_imports)

    messages = []
    enums = []

    for pkg_name in ordered:
        if pkg_name not in packages:
            continue
        pkg = packages[pkg_name]
        pkg_files = _pkg_generated_files(pkg_name)
        pkg_pascal = pascal_case(pkg_name)

        for msg_name, msg in pkg.messages.items():
            gen_files = dict(pkg_files)
            _type_headers(gen_files, pkg_name, msg_name)
            # C#: one file per message — {PascalPkg}/Messages/{MsgName}.cs
            if build_flags.get('csharp'):
                gen_files['csharp'] = _relpath(
                    os.path.join(os.path.abspath(paths['csharp']),
                                 pkg_pascal, 'Messages', f'{_ov("csharp", pkg_name, msg_name)}.cs'))

            # Build oneof summary list
            oneof_entries = []
            for oneof_name, oneof in msg.oneofs.items():
                variant_list = [
                    {"disc_val": dv, "field_name": fn, "field_size": fs}
                    for dv, fn, fs in oneof.variant_info
                ] if oneof.variant_info else []
                oneof_entries.append({
                    "name": oneof_name,
                    "size": oneof.size,
                    "base_size": oneof.base_size,
                    "variable": oneof.variable,
                    "auto_discriminator": oneof.auto_discriminator,
                    "discriminator_type": oneof.discriminator_type,
                    "min_size_override": oneof.min_size_override,
                    "max_size_override": oneof.max_size_override,
                    "variants": variant_list,
                })

            # magic_bytes is a (byte1, byte2) tuple after validate(); convert to list
            magic = list(msg.magic_bytes) if msg.magic_bytes is not None else None

            messages.append({
                "name": msg_name,
                "package": pkg_name,
                "source_file": os.path.basename(msg.source_file) if msg.source_file else None,
                "msgid": msg.id,
                "max_size": msg.size,
                "base_size": msg.base_size,
                "min_size": msg.min_size,
                "is_variable": msg.variable,
                "is_envelope": msg.is_envelope,
                "extensions_start": msg.extensions_start if msg.extensions_start else None,
                "magic_bytes": magic,
                "oneofs": oneof_entries if oneof_entries else None,
                "generated_files": _generated_file_entries(
                    pkg, msg_name, gen_files
                ),
            })

            # Nested enums (message-scoped): appear in the same file as the parent message
            for nested_enum_name, nested_enum in msg.enums.items():
                nested_gen_files = {}
                for lang, rel_path in gen_files.items():
                    # Nested enums share the parent message's generated file
                    nested_gen_files[lang] = rel_path

                def _nested_enum_symbol_info(lang, pkg_, msg_name_, enum_name_):
                    pkg_name_ = pkg_.name
                    source_msg_name_ = msg_name_
                    enum_name_ = _ov(lang, pkg_name_, msg_name_, enum_name_)
                    msg_name_ = _ov(lang, pkg_name_, msg_name_)
                    pkg_pascal_ = pascal_case(pkg_name_)
                    flat_name = f'{pkg_pascal_}{msg_name_}{enum_name_}'

                    if lang == 'c':
                        return None, flat_name, flat_name

                    if lang == 'cpp':
                        # C++ always uses structframe::<pkg_name> nested namespace
                        ns = f'structframe::{camel_to_snake_case(pkg_name_)}'
                        element = f'{msg_name_}::{enum_name_}'
                        return ns, element, f'{ns}::{msg_name_}::{enum_name_}'

                    if lang == 'py':
                        ns = f'{py_package}.{pkg_name_}'
                        return ns, enum_name_, f'{ns}.{msg_name_}.{enum_name_}'

                    if lang in ('ts', 'js'):
                        element = f'{msg_name_}{enum_name_}'
                        return None, element, element

                    if lang == 'rust':
                        element = f'{msg_name_}{enum_name_}'
                        ns = pkg_name_
                        return ns, element, f'{ns}::{element}'

                    if lang == 'csharp':
                        ns = f'StructFrame.{pkg_pascal_}'
                        # Apply the same collision-avoidance logic as csharp_gen.py:
                        # if the enum name matches a field property name, add 'Enum' suffix
                        field_property_names = {
                            pascal_case(_ov('csharp', pkg_name_, source_msg_name_, f))
                            for f in msg.fields}  # noqa: B023 -- called within this iteration
                        effective_name = f'{enum_name_}Enum' if enum_name_ in field_property_names else enum_name_
                        return ns, effective_name, f'{ns}.{msg_name_}.{effective_name}'

                    return None, enum_name_, enum_name_

                nested_entries = {}
                for lang, rel_path in nested_gen_files.items():
                    namespace_, element_, qualified_ = _nested_enum_symbol_info(
                        lang, pkg, msg_name, nested_enum_name)
                    nested_entries[lang] = {
                        "path": rel_path,
                        "namespace": namespace_,
                        "element": element_,
                        "qualified_element": qualified_,
                    }

                enums.append({
                    "name": nested_enum_name,
                    "package": pkg_name,
                    "parent_message": msg_name,
                    "source_file": os.path.basename(msg.source_file) if msg.source_file else None,
                    "generated_files": nested_entries,
                })

        for enum_name, enum in pkg.enums.items():
            gen_files = dict(pkg_files)
            _type_headers(gen_files, pkg_name, enum_name)
            # C#: one file per enum — {PascalPkg}/Enums/{EnumName}.cs
            if build_flags.get('csharp'):
                gen_files['csharp'] = _relpath(
                    os.path.join(os.path.abspath(paths['csharp']),
                                 pkg_pascal, 'Enums', f'{_ov("csharp", pkg_name, enum_name)}.cs'))
            enums.append({
                "name": enum_name,
                "package": pkg_name,
                "source_file": os.path.basename(enum.source_file) if enum.source_file else None,
                "generated_files": _generated_file_entries(
                    pkg, enum_name, gen_files
                ),
            })

    catalog = {
        "messages": messages,
        "enums": enums,
    }

    catalog_file = os.path.join(catalog_path, "sf_compile.json")
    return {catalog_file: json.dumps(catalog, indent=2) + "\n"}
