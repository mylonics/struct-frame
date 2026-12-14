"""Per-language output: file contents for each generator, umbrella headers and barrels,
project files, and copying the runtimes next to the generated code."""

import os
import re
import shutil
import time
import contextlib
import filecmp
import fnmatch
import keyword
from struct_frame import FileCGen
from struct_frame import FileTsGen, TestTsGen
from struct_frame import FileJsGen, TestJsGen
from struct_frame.ts_js_base import prune_package_imports
from struct_frame import FilePyGen
from struct_frame import FileGqlGen
from struct_frame import FileCppGen
from struct_frame import FileCSharpGen
from struct_frame import FileRustGen, TestRustGen
from struct_frame import TestCppGen
from struct_frame import TestPyGen
from struct_frame import TestCGen
from struct_frame import TestCSharpGen
from struct_frame.csharp_gen import cs_schema_name_suppressions
from struct_frame import pascal_case
from struct_frame import camel_to_snake_case

from struct_frame.compiler import state as _state
from struct_frame.compiler.state import package_imports, packages
from struct_frame.compiler.validate import combined_wire_hash
from struct_frame.compiler.languages import DEFAULT_PY_PACKAGE, PY_RUNTIME_MODULES
from struct_frame.compiler.model import Message
from struct_frame.compiler.cache import get_version

def needs_extended_payload_types():
    """
    Determine if only Extended* payload types should be used.

    Returns True if:
    - Any package has a package ID, OR
    - Any message ID is >= 256

    When this returns True, only Extended* payload types should be generated:
    - ExtendedMsgIds, Extended, ExtendedMinimal, ExtendedMultiSystemStream, ExtendedLength

    Standard payload types (Minimal, Default, SysComp, Seq, MultiSystemStream)
    and their profiles (ProfileStandard, ProfileSensor, ProfileIPC) should not be generated.
    """
    for pkg_name, pkg in packages.items():
        # Check if package has package ID
        if pkg.package_id is not None:
            return True

        # Check if any message ID >= 256
        for msg_name, msg in pkg.messages.items():
            if msg.id is not None and msg.id >= 256:
                return True

    return False


def _message_dependencies(msg, pkg):
    """Names of same-package messages that *msg* embeds (via fields or oneof variants)."""
    deps = set()
    fields = list(msg.fields.values())
    for oneof in msg.oneofs.values():
        fields.extend(oneof.fields.values())
    for field in fields:
        ref = field.type_ref
        if isinstance(ref, Message) and pkg.messages.get(ref.name) is ref and ref is not msg:
            deps.add(ref.name)
    return deps


def dependency_ordered_messages(pkg):
    """Return the package's messages as ``[(name, Message), ...]`` in a stable order.

    Messages are listed dependencies-first (a message that embeds another
    follows it); messages that are not ordered relative to each other are
    sorted by name.  The result therefore depends only on the schema, never on
    the order declarations were written, split across files, or imported.
    """
    import heapq

    names = list(pkg.messages.keys())
    deps = {name: _message_dependencies(pkg.messages[name], pkg) for name in names}
    dependants = {name: [] for name in names}
    remaining = {}
    for name in names:
        remaining[name] = len(deps[name])
        for dep in deps[name]:
            dependants[dep].append(name)

    ready = [name for name in names if remaining[name] == 0]
    heapq.heapify(ready)
    ordered = []
    while ready:
        name = heapq.heappop(ready)
        ordered.append(name)
        for dependant in dependants[name]:
            remaining[dependant] -= 1
            if remaining[dependant] == 0:
                heapq.heappush(ready, dependant)

    # Anything left is part of a dependency cycle (rejected by validation, but
    # stay deterministic regardless).
    ordered.extend(sorted(name for name in names if name not in set(ordered)))
    return [(name, pkg.messages[name]) for name in ordered]


def normalize_output_order():
    """Put parsed declarations into a stable, dependency-aware order.

    Parse and import order must not influence generated output, otherwise
    reorganising or splitting source files churns every generated file.
    After this runs:

    * packages are in dependency-first topological order (name tie-break)
    * each package's import list follows that same order
    * enums are sorted by name
    * messages are listed dependencies-first, then by name

    Order that is part of the schema is left untouched: message fields,
    oneof variants (``field_order`` discriminators depend on them), enum
    entries and message-scoped enums keep their declaration order.
    """
    order = topological_sort_packages(packages, package_imports)
    rank = {name: index for index, name in enumerate(order)}

    reordered = [(name, packages[name]) for name in order]
    packages.clear()
    packages.update(reordered)

    for pkg_name, imported in list(package_imports.items()):
        package_imports[pkg_name] = sorted(
            imported, key=lambda name: (rank.get(name, len(rank)), name))

    for pkg in packages.values():
        pkg.enums = {name: pkg.enums[name] for name in sorted(pkg.enums)}
        pkg.messages = dict(dependency_ordered_messages(pkg))


@contextlib.contextmanager
def language_model(lang, name_overrides):
    """Temporarily swap ``packages`` for the model renamed for *lang*.

    Generators read the module-level ``packages`` dict.  When name overrides
    exist for *lang*, they run against a renamed deep copy (same wire layout,
    different declaration names); otherwise nothing changes.
    """
    if name_overrides is None or not name_overrides.has_language(lang):
        yield
        return
    original = dict(packages)
    renamed = name_overrides.apply(lang, original)
    packages.clear()
    packages.update(renamed)
    try:
        yield
    finally:
        packages.clear()
        packages.update(original)


def printPackages():
    for key, value in packages.items():
        print(value)


def topological_sort_packages(pkgs, pkg_imports):
    """Return package names in dependency-first topological order (Kahn's BFS).

    Packages with no dependencies come first so that an aggregate include file
    can list them in the order a compiler needs to see them.

    Args:
        pkgs:        dict {pkg_name: Package}
        pkg_imports: dict {pkg_name: [imported_pkg_name, ...]}

    Returns:
        list of package names in topological order
    """
    from collections import deque

    # Build in-degree count and adjacency list (dependency → dependant)
    in_degree = {name: 0 for name in pkgs}
    dependants = {name: [] for name in pkgs}

    for pkg_name, deps in pkg_imports.items():
        if pkg_name not in pkgs:
            continue
        for dep in deps:
            if dep not in pkgs:
                continue
            in_degree[pkg_name] += 1
            dependants[dep].append(pkg_name)

    # Start with packages that have no dependencies
    queue = deque(name for name, deg in in_degree.items() if deg == 0)
    # Sort for determinism when multiple packages have the same degree
    queue = deque(sorted(queue))
    result = []

    while queue:
        pkg_name = queue.popleft()
        result.append(pkg_name)
        for dep in sorted(dependants[pkg_name]):
            in_degree[dep] -= 1
            if in_degree[dep] == 0:
                queue.append(dep)

    # Append any remaining packages (handles cycles or disconnected nodes)
    for name in sorted(pkgs):
        if name not in result:
            result.append(name)

    return result



def generateCFileStrings(path, equality=False, generate_tests=False):
    out = {}
    for key, value in packages.items():
        name = os.path.join(path, value.name + ".structframe.h")
        imported = package_imports.get(value.name, [])
        data = ''.join(FileCGen.generate(
            value, imported_packages=imported, equality=equality))
        out[name] = data
        for rel, content in FileCGen.generate_type_headers(value, equality=equality).items():
            out[os.path.join(path, *rel.split('/'))] = content

        if generate_tests:
            test_name = os.path.join(path, value.name + ".tests.h")
            out[test_name] = ''.join(TestCGen.generate(value))
            roundtrip_name = os.path.join(path, "test_roundtrip_" + value.name + ".c")
            out[roundtrip_name] = ''.join(TestCGen.generate_roundtrip_main(value))

    if 'structframe_all' not in {camel_to_snake_case(p.name) for p in packages.values()}:
        out[os.path.join(path, UMBRELLA_BASENAME + ".h")] = _umbrella_c_header()
    return out


# Umbrella header that includes every generated package header (C and C++).
UMBRELLA_BASENAME = "structframe_all"


def _umbrella_c_header():
    with_info = [p for p in packages.values() if p.messages]
    lines = ['/* Automatically generated struct frame header */\n',
             f'/* Generated by struct-frame {get_version()}. */\n\n',
             '/* Includes every package header generated together and looks message IDs up\n',
             ' * across all of them. */\n\n',
             '#pragma once\n']
    lines += [f'#include "{p.name}.structframe.h"\n' for p in packages.values()]
    lines += ['\n/* Wire hash of all the packages above together (sf_combine_wire_hashes over their\n',
              ' * WIRE_HASH values). Give it to sf_node_init: heartbeats carry it, so a peer built\n',
              ' * from another schema is reported as a schema mismatch. */\n',
              f'#define {UMBRELLA_BASENAME.upper()}_WIRE_HASH ((uint32_t){combined_wire_hash(packages)}u)\n']
    lines += ['\n#ifdef __cplusplus\nextern "C" {\n#endif\n\n',
              '/* Message info (size, checksum magic bytes) for an ID from any package above.\n',
              ' * Effective IDs are unique across packages, so at most one package knows an ID.\n',
              ' * Pass this to the readers when frames of several packages share a stream. */\n',
              f'static inline bool {UMBRELLA_BASENAME}_get_message_info(uint16_t msg_id, '
              'message_info_t* info) {\n']
    if with_info:
        calls = [f'{camel_to_snake_case(p.name)}_get_message_info(msg_id, info)' for p in with_info]
        lines.append('    return ' + '\n        || '.join(calls) + ';\n')
    else:
        lines.append('    (void)msg_id;\n    (void)info;\n    return false;\n')
    lines += ['}\n\n#ifdef __cplusplus\n}\n#endif\n']
    return ''.join(lines)


def _umbrella_cpp_header():
    with_info = [p for p in packages.values() if p.messages]
    lines = ['/* Automatically generated struct frame header for C++ */\n',
             f'/* Generated by struct-frame {get_version()}. */\n\n',
             '/* Includes every package header generated together and looks message IDs up\n',
             ' * across all of them. */\n\n',
             '#pragma once\n',
             '#include <frame_base.hpp>\n']
    lines += [f'#include "{p.name}.structframe.hpp"\n' for p in packages.values()]
    lines += ['\nnamespace structframe {\n\n',
              '/* Wire hash of all the packages above together (combine_wire_hashes over their\n',
              ' * WIRE_HASH values). Give it to the node: heartbeats carry it, so a peer built\n',
              ' * from another schema is reported as a schema mismatch. */\n',
              f'inline constexpr uint32_t WIRE_HASH = {combined_wire_hash(packages)}u;\n\n',
              '/* Message info (size, checksum magic bytes) for an ID from any package above.\n',
              ' * Effective IDs are unique across packages, so at most one package knows an ID.\n',
              ' * Pass it to the readers when frames of several packages share a stream:\n',
              ' *   ProfileStandardAccumulatingReader reader(structframe::get_message_info); */\n',
              'inline MessageInfo get_message_info(uint16_t msg_id) {\n']
    if with_info:
        lines.append('    MessageInfo info;\n')
        for p in with_info:
            ns = camel_to_snake_case(p.name)
            lines.append(f'    info = {ns}::get_message_info(msg_id);\n')
            lines.append('    if (info.valid) return info;\n')
        lines.append('    return info;\n')
    else:
        lines.append('    (void)msg_id;\n    return MessageInfo{};\n')
    lines += ['}\n\n}  // namespace structframe\n']
    return ''.join(lines)


def generateTsFileStrings(path, equality=False, generate_tests=False):
    import json as _json
    out = {}
    pkg_names = []
    for key, value in packages.items():
        kebab_name = value.name.replace('_', '-')
        name = os.path.join(path, kebab_name + ".structframe.ts")
        data = prune_package_imports(''.join(FileTsGen.generate(
            value, use_class_based=True, packages=packages, equality=equality)))
        out[name] = data
        pkg_names.append(kebab_name)

        # Generate test file alongside the package output if requested.
        # Mirrors the Python/C++ generator pattern: emit a runnable
        # ``test_roundtrip_<package>.ts`` containing dummy-value factories,
        # round-trip verifier, and a ``main`` entrypoint.
        if generate_tests:
            imported = package_imports.get(value.name, [])
            test_name = os.path.join(path, "test_roundtrip_" + value.name + ".ts")
            test_data = ''.join(TestTsGen.generate(value, imported_packages=imported))
            out[test_name] = test_data

    # index.ts barrel: the runtime's exports plus one namespace per generated package
    # (`export * as hello from ...`), so the output folder is a self-contained package.
    # Namespaces, because every package exports getMessageInfo / decodeMessage.
    out[os.path.join(path, 'index.ts')] = _barrel('ts', [
        f"export * as {value.name} from './{value.name.replace('_', '-')}.structframe';"
        for value in sorted(packages.values(), key=lambda p: p.name)])
    if pkg_names:

        pkg_json = {
            "exports": {
                ".": {
                    "import": "./index.ts",
                    "types": "./index.ts"
                }
            }
        }
        out[os.path.join(path, 'package.json')] = _json.dumps(
            pkg_json, indent=2) + '\n'

    return out


def generateJsFileStrings(path, equality=False, generate_tests=False):
    out = {}
    pkg_names = []
    for key, value in packages.items():
        kebab_name = value.name.replace('_', '-')
        name = os.path.join(path, kebab_name + ".structframe.js")
        data = prune_package_imports(''.join(FileJsGen.generate(
            value, use_class_based=True, packages=packages, equality=equality)))
        out[name] = data
        pkg_names.append(kebab_name)

        # Generate test file alongside the package output if requested.
        # Mirrors the Python/C++ generator pattern: emit a runnable
        # ``test_roundtrip_<package>.js`` containing dummy-value factories,
        # round-trip verifier, and a ``main`` entrypoint.
        if generate_tests:
            imported = package_imports.get(value.name, [])
            test_name = os.path.join(path, "test_roundtrip_" + value.name + ".js")
            test_data = ''.join(TestJsGen.generate(value, imported_packages=imported))
            out[test_name] = test_data

    # index.js barrel: the runtime's exports plus one property per generated package.
    out[os.path.join(path, 'index.js')] = _barrel('js', [
        f"exports.{value.name} = require('./{value.name.replace('_', '-')}.structframe');"
        for value in sorted(packages.values(), key=lambda p: p.name)])

    return out


def _barrel(lang, package_lines):
    """The runtime's index.ts / index.js followed by the generated packages' exports."""
    runtime_index = os.path.join(_state.BOILERPLATE_ROOT, lang, 'index.' + lang)
    with open(runtime_index, 'r', encoding='utf-8') as f:
        text = f.read().rstrip('\n') + '\n'
    if package_lines:
        text += ('\n// Generated packages (struct-frame %s), one namespace per package:\n'
                 % get_version())
        text += '\n'.join(package_lines) + '\n'
        text += ('\n// Wire hash of all these packages together (combineWireHashes over their\n'
                 '// WIRE_HASH values). Give it to the node: heartbeats carry it, so a peer built\n'
                 '// from another schema is reported as a schema mismatch.\n')
        value = combined_wire_hash(packages)
        text += (f'export const WIRE_HASH = {value};\n' if lang == 'ts'
                 else f'exports.WIRE_HASH = {value};\n')
    return text


def generatePyFileStrings(path, equality=False, generate_tests=False,
                          py_package=DEFAULT_PY_PACKAGE):
    out = {}

    # One package, PATH/<py_package>/, holds the runtime (copied in by main) and one module
    # per schema package. Everything inside imports relatively, so the package also works
    # nested inside the user's own package.
    generated_path = os.path.join(path, py_package)

    # __init__.py: the runtime's exports plus each schema package as a submodule.
    module_names = sorted(p.name for p in packages.values())
    out[os.path.join(generated_path, "__init__.py")] = _py_package_init(module_names)

    # Generate message files in the generated package
    for key, value in packages.items():
        name = os.path.join(generated_path, value.name + ".py")
        imported_pkg_names = package_imports.get(value.name, [])
        imported_pkg_objects = {n: packages[n]
                                for n in imported_pkg_names if n in packages}
        data = FilePyGen.render(value, imported_packages=imported_pkg_names,
                                imported_package_objects=imported_pkg_objects, equality=equality)
        out[name] = data

        # Generate test file if requested
        if generate_tests:
            test_name = os.path.join(generated_path, value.name + "_tests.py")
            test_data = ''.join(TestPyGen.generate(value, imported_packages=imported_pkg_names))
            out[test_name] = test_data
            # Standalone round-trip runner: a tiny wrapper that just imports the
            # tests module and invokes its ``__main__`` entry point. Generated
            # alongside as ``test_roundtrip_<package>.py`` so the test runner
            # can launch it directly per .sf file.
            roundtrip_name = os.path.join(path, "test_roundtrip_" + value.name + ".py")
            out[roundtrip_name] = (
                '#!/usr/bin/env python3\n'
                '"""Standalone round-trip test runner for package \'%s\'.\n'
                'Generated by struct-frame %s. Exercises every message across all 5 frame profiles."""\n'
                'import os, runpy, sys\n'
                'HERE = os.path.dirname(os.path.abspath(__file__))\n'
                'sys.path.insert(0, HERE)\n'
                'runpy.run_module("%s.%s_tests", run_name="__main__")\n'
            ) % (value.name, get_version(), py_package, value.name)

    return out


def _py_package_init(module_names):
    """The runtime's __init__.py followed by imports of the generated modules."""
    runtime_init = os.path.join(_state.BOILERPLATE_ROOT, 'py', '__init__.py')
    with open(runtime_init, 'r', encoding='utf-8') as f:
        text = f.read().rstrip('\n') + '\n'
    if module_names:
        text += ('\n# Generated packages (struct-frame %s): `from <this package> import robot`, '
                 'then robot.Status.\n' % get_version())
        text += 'from . import %s\n' % ', '.join(module_names)
        text += '__all__ += [%s]\n' % ', '.join(repr(n) for n in module_names)
        text += ('\n# Wire hash of all these packages together (system_node.combine_wire_hashes over\n'
                 '# their WIRE_HASH values). Give it to the node: heartbeats carry it, so a peer\n'
                 '# built from another schema is reported as a schema mismatch.\n')
        text += 'WIRE_HASH = %d\n' % combined_wire_hash(packages)
        text += "__all__ += ['WIRE_HASH']\n"
    return text


def check_python_package_names(py_package, generate_tests=False):
    """Errors for a --py-package value or schema package names the Python output cannot use."""
    errors = []
    if not py_package.isidentifier() or keyword.iskeyword(py_package):
        errors.append(f"--py-package '{py_package}' is not a valid Python identifier")
    elif py_package == 'struct_frame':
        errors.append("--py-package 'struct_frame' would shadow the struct-frame generator's own "
                      "package; choose another name")
    for pkg in packages.values():
        if pkg.name in PY_RUNTIME_MODULES:
            errors.append(f"package '{pkg.name}' has the same name as a module of the Python "
                          f"runtime ({', '.join(PY_RUNTIME_MODULES)}); rename the package")
        elif generate_tests and pkg.name.endswith('_tests') and pkg.name[:-6] in {
                p.name for p in packages.values()}:
            errors.append(f"package '{pkg.name}' collides with the generated test module of "
                          f"package '{pkg.name[:-6]}'")
    return errors


def generateCppFileStrings(path, equality=False, generate_tests=False):
    out = {}
    for key, value in packages.items():
        name = os.path.join(path, value.name + ".structframe.hpp")
        imported = package_imports.get(value.name, [])
        data = ''.join(FileCppGen.generate(
            value, imported_packages=imported, equality=equality))
        out[name] = data
        for rel, content in FileCppGen.generate_type_headers(value, equality=equality).items():
            out[os.path.join(path, *rel.split('/'))] = content

        # Generate test file if requested
        if generate_tests:
            test_name = os.path.join(path, value.name + ".tests.hpp")
            test_data = ''.join(TestCppGen.generate(value))
            out[test_name] = test_data
            # Standalone round-trip main file with full ``main()``: compile this
            # single .cpp (with -I<gen_dir>) to get a binary that runs
            # round-trip tests for every message across all 5 profiles.
            roundtrip_name = os.path.join(path, "test_roundtrip_" + value.name + ".cpp")
            roundtrip_data = ''.join(TestCppGen.generate_roundtrip_main(value))
            out[roundtrip_name] = roundtrip_data
    out[os.path.join(path, UMBRELLA_BASENAME + ".hpp")] = _umbrella_cpp_header()
    return out


def generateRustFileStrings(path, equality=False, generate_tests=False):
    out = {}
    # Collect all packages being generated now
    new_package_names = []
    for key, value in packages.items():
        name = os.path.join(path, value.name + ".structframe.rs")
        data = ''.join(FileRustGen.generate(value, equality=equality))
        out[name] = data
        new_package_names.append(value.name)

        # Standalone round-trip binary per package: a single .rs file with
        # ``fn main()`` that exercises every message across all 5 profiles.
        if generate_tests:
            test_name = os.path.join(path, "test_roundtrip_" + value.name + ".rs")
            test_data = ''.join(TestRustGen.generate(value))
            out[test_name] = test_data

    out.update(rust_crate_files(path, new_package_names, generate_tests))
    return out


def rust_crate_files(path, new_package_names, generate_tests=False):
    """lib.rs and Cargo.toml for the generated crate.

    They cover every package in the directory, including ones written by earlier runs for other
    schemas, so they are rebuilt after stale outputs are pruned.
    """
    out = {}
    # Discover ALL .structframe.rs files in the output directory (from previous runs)
    all_package_names = list(new_package_names)
    if os.path.exists(path):
        for fname in sorted(os.listdir(path)):
            if fname.endswith('.structframe.rs'):
                pkg_name = fname[:-len('.structframe.rs')]
                if pkg_name not in all_package_names:
                    all_package_names.append(pkg_name)

    # Generate lib.rs and Cargo.toml for the generated crate. We also need to
    # account for test_roundtrip_*.rs files about to be written this run that
    # don't yet exist on disk: write them out first via the returned dict and
    # then synthesize the Cargo.toml binary list from the union.
    out[os.path.join(path, "lib.rs")] = FileRustGen.generate_lib_rs(
        sorted(all_package_names))
    cargo_toml = FileRustGen.generate_cargo_toml(output_path=path)
    # Append [[bin]] entries for newly-generated test files not yet on disk.
    if generate_tests:
        existing = set()
        if os.path.exists(path):
            existing = {f for f in os.listdir(path)
                        if f.startswith('test_roundtrip_') and f.endswith('.rs')}
        for pkg_name in new_package_names:
            fname = "test_roundtrip_" + pkg_name + ".rs"
            if fname not in existing:
                bin_name = fname[:-3]
                cargo_toml += f'\n[[bin]]\nname = "{bin_name}"\npath = "{fname}"\n'
    out[os.path.join(path, "Cargo.toml")] = cargo_toml
    return out


def generateCSharpFileStrings(path, equality=False, namespace='StructFrame.Generated', generate_tests=False):
    out = {}
    for key, value in packages.items():
        # Generate per-file output into a package subfolder
        pkg_folder = os.path.join(path, pascal_case(value.name))
        per_file = FileCSharpGen.generate_per_file(value, equality=equality)
        for filename, content in per_file.items():
            out[os.path.join(pkg_folder, filename)] = content

        # Always generate SDK interface (inside package folder)
        from struct_frame.csharp_sdk_interface_gen import generate_csharp_sdk_interface
        sdk_name = os.path.join(pkg_folder, "SdkInterface.cs")
        sdk_data = generate_csharp_sdk_interface(value)
        out[sdk_name] = sdk_data

        if generate_tests:
            test_name = os.path.join(pkg_folder, "test_roundtrip_" + value.name + ".cs")
            out[test_name] = ''.join(TestCSharpGen.generate(value, namespace=namespace))

    out[os.path.join(path, "AllPackages.cs")] = _csharp_all_packages_file()

    # Always generate .csproj so consumers can use <ProjectReference>
    csproj_name = os.path.join(path, "StructFrame.csproj")
    csproj_data = _generateCSharpProjectFile(namespace)
    out[csproj_name] = csproj_data

    return out


def _csharp_all_packages_file():
    """AllPackages.cs: facts about the packages generated together (their combined wire hash).

    Named like the C/C++ umbrella header (structframe_all.h); each package is a namespace
    beside it (StructFrame.<Package>), so the class name must not be a likely package name.
    """
    return (f'// Automatically generated struct frame code for C#\n'
            f'// Generated by struct-frame {get_version()}.\n\n'
            'namespace StructFrame\n{\n'
            '    /// <summary>The packages generated together into this project.</summary>\n'
            '    public static class AllPackages\n    {\n'
            '        /// <summary>Wire hash of all the packages together (<see cref="Node.WireHash.Combine"/>\n'
            '        /// over their WIRE_HASH values). Give it to the node: heartbeats carry it, so a\n'
            '        /// peer built from another schema is reported as a schema mismatch.</summary>\n'
            + cs_schema_name_suppressions('        ', 'WIRE_HASH',
                                          justification='WIRE_HASH is spelled the same in every language.') +
            f'        public const uint WIRE_HASH = {combined_wire_hash(packages)}U;\n'
            '    }\n}\n')


def _generateCSharpProjectFile(namespace):
    """Generate a .csproj file for the generated C# code.

    Produces an SDK-style class library project that auto-includes all .cs files.
    Consumers can reference this via <ProjectReference> instead of listing
    individual generated files.

    The Framework folder (Types, Framing, Profiles, Sdk core) and all generated
    message/SdkInterface files are always included. The Transports/ folder is
    always copied; transport implementations are excluded from compilation by
    default and enabled individually at build time:

      dotnet build -p:IncludeSerialTransport=true    # Serial (System.IO.Ports)
      dotnet build -p:IncludeNetCoreServer=true      # TCP, UDP, WebSocket (NetCoreServer)

    Both flags can be combined. The target framework defaults to net10.0 (net11.0+
    apps consume it as is). To build for other frameworks, pass
    -p:TargetFrameworks=net11.0 (plural: NuGet restore ignores a global
    TargetFramework, so -p:TargetFramework fails with NETSDK1005), or set
    TargetFramework/TargetFrameworks in a Directory.Build.props in the consuming
    repository:

      <Project>
        <PropertyGroup>
          <TargetFrameworks>net10.0;net11.0</TargetFrameworks>
        </PropertyGroup>
      </Project>
    """
    project_content = f'''<Project Sdk="Microsoft.NET.Sdk">

  <!-- Core library settings. TargetFramework is a default, not a pin: pass
       -p:TargetFrameworks=... (plural), or set TargetFramework or TargetFrameworks
       in a Directory.Build.props, to build for other frameworks. net11.0 and later
       apps consume the net10.0 build as is. The C# language version follows the
       target framework (C# 14 for net10.0) rather than the installed SDK. -->
  <PropertyGroup>
    <TargetFramework Condition="'$(TargetFramework)' == '' and '$(TargetFrameworks)' == ''">net10.0</TargetFramework>
    <Nullable>enable</Nullable>
    <ImplicitUsings>enable</ImplicitUsings>
    <RootNamespace>{namespace}</RootNamespace>
    <AllowUnsafeBlocks>true</AllowUnsafeBlocks>
    <!-- Ship StructFrame.xml so consumers get IntelliSense for the generated API.
         Not every generated member has a doc comment, so CS1591 is not reported. -->
    <GenerateDocumentationFile Condition="'$(GenerateDocumentationFile)' == ''">true</GenerateDocumentationFile>
    <NoWarn>$(NoWarn);CS1591</NoWarn>
    <IncludeSerialTransport Condition="'$(IncludeSerialTransport)' == ''">false</IncludeSerialTransport>
    <IncludeNetCoreServer Condition="'$(IncludeNetCoreServer)' == ''">false</IncludeNetCoreServer>
  </PropertyGroup>

  <!-- NuGet package metadata. Version and IsPackable keep the SDK defaults (1.0.0, true).
       Override these at pack time:  dotnet pack -p:Version=1.2.3 -p:PackageId=MyMessages
       Or set them in a Directory.Build.props in the consuming repository. -->
  <PropertyGroup>
    <PackageId Condition="'$(PackageId)' == ''">{namespace}</PackageId>
    <Authors Condition="'$(Authors)' == ''">{namespace}</Authors>
    <Description Condition="'$(Description)' == ''">Generated message serialization library produced by struct-frame.</Description>
    <PackageTags Condition="'$(PackageTags)' == ''">struct-frame;serialization;generated</PackageTags>
    <PackageLicenseExpression Condition="'$(PackageLicenseExpression)' == ''">MIT</PackageLicenseExpression>
    <RepositoryType Condition="'$(RepositoryType)' == ''">git</RepositoryType>
  </PropertyGroup>

  <!-- Reproducible builds, symbol packages and Source Link. Builds are deterministic
       by default. ContinuousIntegrationBuild also normalizes source paths; CI=true
       covers GitHub Actions and most CI services, TF_BUILD covers Azure Pipelines.
       Source Link needs no PackageReference: the .NET SDK has it built in (GitHub,
       Azure Repos, GitLab, Bitbucket). Adding a Microsoft.SourceLink.* 8.x package
       replaces the SDK's copy and pulls in Microsoft.Build.Tasks.Git 8.0.0, which is
       flagged by GHSA-23fw-v26w-5fgq. -->
  <PropertyGroup>
    <ContinuousIntegrationBuild Condition="'$(CI)' == 'true' or '$(TF_BUILD)' == 'true'">true</ContinuousIntegrationBuild>
    <IncludeSymbols>true</IncludeSymbols>
    <SymbolPackageFormat>snupkg</SymbolPackageFormat>
    <EmbedUntrackedSources>true</EmbedUntrackedSources>
    <PublishRepositoryUrl>true</PublishRepositoryUrl>
  </PropertyGroup>

  <!-- Define NETCORESERVER_AVAILABLE when NetCoreServer is enabled -->
  <PropertyGroup Condition="'$(IncludeNetCoreServer)' == 'true'">
    <DefineConstants>$(DefineConstants);NETCORESERVER_AVAILABLE</DefineConstants>
  </PropertyGroup>

  <!-- Never compile build intermediates or outputs. The SDK already excludes the
       default obj/ and bin/ via DefaultItemExcludes, so this is a no-op in a normal
       build. It matters when BaseIntermediateOutputPath is redirected (artifacts
       output, a Directory.Build.props override, or a nested project's obj landing
       inside this tree): a leftover AssemblyInfo.cs then gets globbed and the build
       fails with CS0579 duplicate-attribute errors that look nothing like the cause. -->
  <ItemGroup>
    <Compile Remove="**\\obj\\**" />
    <Compile Remove="**\\bin\\**" />
  </ItemGroup>

  <!-- Exclude all transports by default -->
  <ItemGroup>
    <Compile Remove="Framework\\Sdk\\Transports\\**" />
  </ItemGroup>

  <!-- Serial transport: SerialTransport.cs + System.IO.Ports package -->
  <ItemGroup Condition="'$(IncludeSerialTransport)' == 'true'">
    <Compile Include="Framework\\Sdk\\Transports\\SerialTransport.cs" />
    <PackageReference Include="System.IO.Ports" Version="10.0.0" />
  </ItemGroup>

  <!-- Network transports: TCP, UDP, WebSocket + NetCoreServer package -->
  <ItemGroup Condition="'$(IncludeNetCoreServer)' == 'true'">
    <Compile Include="Framework\\Sdk\\Transports\\TcpTransport.cs" />
    <Compile Include="Framework\\Sdk\\Transports\\UdpTransport.cs" />
    <Compile Include="Framework\\Sdk\\Transports\\WebSocketTransport.cs" />
    <PackageReference Include="NetCoreServer" Version="8.0.7" />
  </ItemGroup>

</Project>
'''
    return project_content



# Order in which languages are generated and their runtimes copied.
_GENERATION_ORDER = ('c', 'ts', 'js', 'py', 'cpp', 'csharp', 'gql', 'rust')

_SDK_DIRS = ['struct_frame_sdk', 'Sdk']

# Runtime ("boilerplate") copied next to each language's generated code:
# lang -> names never copied (at any depth). GraphQL has no runtime. The optional SDK
# directory is copied separately, for _SDK_LANGS, by --sdk / --sdk-embedded.
_BOILERPLATE_EXCLUDES = {
    'c': _SDK_DIRS,
    # index.ts / index.js are generated (runtime barrel + the generated packages).
    'ts': _SDK_DIRS + ['index.ts'],
    # boilerplate/js/ is compiled from boilerplate/ts/ via:
    #   node_modules/.bin/tsc -p src/struct_frame/boilerplate/ts/tsconfig.cjs.json
    # Do not hand-edit boilerplate/js/; edit boilerplate/ts/ and recompile.
    'js': _SDK_DIRS + ['index.js'],
    # __init__.py is generated (runtime exports + the generated modules).
    'py': _SDK_DIRS + ['__init__.py'],
    'cpp': _SDK_DIRS,
    # C# always gets Framework/Sdk/Transports; the .csproj decides what compiles:
    #   -p:IncludeSerialTransport=true -> Serial (System.IO.Ports)
    #   -p:IncludeNetCoreServer=true   -> TCP, UDP, WebSocket (NetCoreServer)
    'csharp': [],
    # lib.rs and Cargo.toml are generated.
    'rust': _SDK_DIRS + ['lib.rs', 'Cargo.toml'],
}
_SDK_LANGS = ('ts', 'js', 'py', 'cpp')



def _generate_language(lang, path, args):
    """Return {filename: content} for one language."""
    opts = dict(equality=args.equality, generate_tests=args.generate_tests)
    if lang == 'c':
        return generateCFileStrings(path, **opts)
    if lang == 'ts':
        return generateTsFileStrings(path, **opts)
    if lang == 'js':
        return generateJsFileStrings(path, **opts)
    if lang == 'py':
        return generatePyFileStrings(path, py_package=args.py_package, **opts)
    if lang == 'cpp':
        return generateCppFileStrings(path, **opts)
    if lang == 'csharp':
        return generateCSharpFileStrings(path, namespace=args.csharp_namespace, **opts)
    if lang == 'rust':
        return generateRustFileStrings(path, **opts)
    if lang == 'gql':
        files = {}
        for value in packages.values():
            files[os.path.join(path, value.name + '.graphql')] = ''.join(FileGqlGen.generate(value))
        # One self-contained schema.graphql combining every package.
        files[os.path.join(path, 'schema.graphql')] = FileGqlGen.stitched(packages, get_version())
        return files
    raise ValueError(f"unknown language {lang!r}")


# The struct-frame version in the "Generated by struct-frame X" (and "Generated packages
# (struct-frame X)") comments. Two outputs that differ only here have the same content.
_VERSION_STAMP = re.compile(
    r'(?i)(generated (?:by |packages \()struct-frame )'
    r'(?:unknown|\d+(?:\.\d+)*(?:[.+-]?[a-z][0-9a-z]*)*)')


def _without_version_stamp(text):
    return _VERSION_STAMP.sub(r'\1<version>', text)


def same_generated_content(old, new):
    """True when *old* and *new* differ at most in the struct-frame version they name."""
    return old == new or _without_version_stamp(old) == _without_version_stamp(new)


def write_if_changed(filename, filedata, force=False):
    """Write *filedata* to *filename* unless the file already holds the same content.

    The struct-frame version in the header comment is ignored, so upgrading the generator
    leaves a file whose code did not change alone: its timestamp stays the same (build systems
    do not recompile what includes it) and it keeps naming the version that last changed it.
    *force* writes every file. Returns True when the file was written.
    """
    if not force:
        try:
            with open(filename, 'r', encoding='utf-8') as f:
                existing = f.read()
        except (OSError, UnicodeDecodeError):
            existing = None
        if existing is not None and same_generated_content(existing, filedata):
            return False
    _write_file(filename, filedata)
    return True


def _write_file(filename, filedata):
    dirname = os.path.dirname(filename)
    if dirname and not os.path.exists(dirname):
        os.makedirs(dirname)
    # Retry on transient PermissionError (e.g. Windows file lock from
    # the .NET build server or an IDE holding the .csproj open briefly).
    for attempt in range(5):
        try:
            with open(filename, 'w', encoding='utf-8') as f:
                f.write(filedata)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.5)


# Interpreter and OS droppings that can appear in the installed boilerplate (for example
# __pycache__ after the runtime was imported from site-packages) and must never reach a
# user's output directory.
_NEVER_COPY = ('__pycache__', '*.pyc', '*.pyo', '.DS_Store')


def _never_copy(name):
    return any(fnmatch.fnmatch(name, pattern) for pattern in _NEVER_COPY)


def _copy_if_changed(src, dst, *, follow_symlinks=True):
    """shutil.copy2, except that a destination with the same bytes is left untouched."""
    try:
        if os.path.isfile(dst) and filecmp.cmp(src, dst, shallow=False):
            return dst
    except OSError:
        pass
    return shutil.copy2(src, dst, follow_symlinks=follow_symlinks)


def _copy_function(force):
    return shutil.copy2 if force else _copy_if_changed


def copy_all_files(src_dir, dst_dir, exclude_dirs=None, force=False):
    """Copy every file and directory from src_dir to dst_dir.

    exclude_dirs: names skipped at any depth (e.g. ['struct_frame_sdk', 'Sdk']).
    ``_NEVER_COPY`` names are always skipped. Files already identical at the destination are
    not copied again (their timestamps stay), unless *force* is set.
    """
    exclude_dirs = list(exclude_dirs or [])
    copy = _copy_function(force)
    if not os.path.exists(dst_dir):
        os.makedirs(dst_dir)
    if not os.path.exists(src_dir):
        return
    ignore_fn = shutil.ignore_patterns(*exclude_dirs, *_NEVER_COPY)
    for item in os.listdir(src_dir):
        if item in exclude_dirs or _never_copy(item):
            continue
        src_path = os.path.join(src_dir, item)
        dst_path = os.path.join(dst_dir, item)
        if os.path.isdir(src_path):
            shutil.copytree(src_path, dst_path, dirs_exist_ok=True, ignore=ignore_fn,
                            copy_function=copy)
        elif os.path.isfile(src_path):
            copy(src_path, dst_path)


def copy_sdk_files(lang, src_dir, dst_dir, embedded=False, include_asio=False, force=False):
    """Copy a language's SDK directory (struct_frame_sdk/, or Sdk/ for C#).

    For C++, ``embedded`` (or no ``include_asio``) leaves out ASIO and the network transports.
    Files already identical at the destination are left alone unless *force* is set.
    """
    copy = _copy_function(force)
    sdk_src = os.path.join(src_dir, "struct_frame_sdk")
    sdk_dst = os.path.join(dst_dir, "struct_frame_sdk")
    if not os.path.exists(sdk_src):
        sdk_src = os.path.join(src_dir, "Sdk")
        sdk_dst = os.path.join(dst_dir, "Sdk")
    if not os.path.exists(sdk_src):
        return
    if not os.path.exists(sdk_dst):
        os.makedirs(sdk_dst)

    exclude_items = []
    if lang == 'cpp' and (embedded or not include_asio):
        exclude_items = ['asio.hpp', 'asio', 'asio-repo', 'network_transports.hpp', 'sdk.hpp']

    # ASIO ships as a git submodule. Never copy the symlink or the multi-megabyte submodule
    # verbatim; copy just the headers from their real location below.
    asio_headers = os.path.join(sdk_src, 'asio-repo', 'asio', 'include', 'asio')
    copy_asio = lang == 'cpp' and 'asio' not in exclude_items and os.path.isdir(asio_headers)
    if copy_asio:
        exclude_items = list(exclude_items) + ['asio', 'asio-repo']

    for item in os.listdir(sdk_src):
        if item in exclude_items or _never_copy(item):
            continue
        src_path = os.path.join(sdk_src, item)
        dst_path = os.path.join(sdk_dst, item)
        if os.path.islink(src_path) and not os.path.exists(os.path.realpath(src_path)):
            continue  # broken symlink
        if os.path.isfile(src_path):
            copy(src_path, dst_path)
        elif os.path.isdir(src_path):
            shutil.copytree(src_path, dst_path, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(*_NEVER_COPY), copy_function=copy)

    if copy_asio:
        shutil.copytree(asio_headers, os.path.join(sdk_dst, 'asio'), dirs_exist_ok=True,
                        copy_function=copy)
