"""Generation cache: generator fingerprint, schema and documentation hashes, the
generation hash file and the manifest of written files."""

import os
import hashlib
import json

from struct_frame.compiler.state import package_imports
from struct_frame.compiler.languages import LANG_KEYS, enabled_languages, output_path

HASH_FILENAME = ".structframe.hash"

# Per-output-directory record of which files each root schema generated, so a later run can
# delete the files a schema no longer produces (renamed/removed messages and packages).
MANIFEST_FILENAME = ".structframe-manifest.json"


def _manifest_key(schema_path, out_dir, scope=""):
    """Stable key for a root schema: its path relative to the output directory, '/'-separated.

    *scope* names the set of languages written to the directory in this run (e.g. ``c`` or
    ``c+cpp``). Separate per-language runs into one directory therefore never see each other's
    files as their own, and so never prune them.
    """
    try:
        rel = os.path.relpath(os.path.abspath(schema_path), os.path.abspath(out_dir))
    except ValueError:  # different drive on Windows
        rel = os.path.abspath(schema_path)
    rel = rel.replace(os.sep, "/")
    return f"{rel}#{scope}" if scope else rel


def _load_manifest(out_dir):
    try:
        with open(os.path.join(out_dir, MANIFEST_FILENAME), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def prune_stale_outputs(out_dir, schema_path, generated_files, scope=""):
    """Delete files that *schema_path* generated into *out_dir* last time but not this time.

    Only files listed for this same schema and *scope* in the directory's manifest are
    candidates, and a file any other entry still claims is kept, so several schemas (or several
    per-language runs) can share one output directory. Returns the deleted paths and updates
    the manifest.
    """
    out_abs = os.path.abspath(out_dir)
    current = sorted({os.path.relpath(os.path.abspath(f), out_abs).replace(os.sep, "/")
                      for f in generated_files
                      if os.path.abspath(f).startswith(out_abs + os.sep)})
    manifest = _load_manifest(out_dir)
    key = _manifest_key(schema_path, out_dir, scope)
    claimed_elsewhere = {f for k, files in manifest.items() if k != key for f in files}
    removed = []
    for rel in manifest.get(key, []):
        if rel in current or rel in claimed_elsewhere or rel.startswith("../") or os.path.isabs(rel):
            continue
        target = os.path.join(out_abs, *rel.split("/"))
        if os.path.isfile(target):
            os.remove(target)
            removed.append(target)
            # Drop directories the deletion left empty (C# Messages/ folders etc.).
            parent = os.path.dirname(target)
            while parent != out_abs and os.path.isdir(parent) and not os.listdir(parent):
                os.rmdir(parent)
                parent = os.path.dirname(parent)
    manifest[key] = current
    os.makedirs(out_abs, exist_ok=True)
    with open(os.path.join(out_abs, MANIFEST_FILENAME), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
        f.write("\n")
    return removed


def get_version():
    """The struct-frame version of the code that is running.

    A source checkout (``src/struct_frame`` next to ``pyproject.toml``) reports its own
    version, so running from ``src`` with an older release installed does not report the
    installed release. Otherwise the installed package metadata is used.
    """
    try:
        import pathlib
        src_dir = pathlib.Path(__file__).resolve().parents[2]  # src/struct_frame/compiler/cache.py
        pyproject_path = src_dir.parent / "pyproject.toml"
        if src_dir.name == 'src' and pyproject_path.exists():
            with open(pyproject_path, 'r', encoding='utf-8') as f:
                in_project = False
                for line in f:
                    stripped = line.strip()
                    if stripped.startswith('['):
                        in_project = stripped == '[project]'
                    elif in_project and stripped.startswith('version'):
                        # Parse: version = "0.6.3"
                        parts = stripped.split('=', 1)
                        if len(parts) == 2:
                            return parts[1].strip().strip('"\'')
    except (OSError, UnicodeDecodeError):
        pass

    try:
        from importlib.metadata import PackageNotFoundError, version as get_pkg_version
        return get_pkg_version('struct-frame')
    except (ImportError, PackageNotFoundError):
        pass
    return "unknown"


_GENERATOR_FINGERPRINT = None
_FINGERPRINT_SKIP_DIRS = {'__pycache__', 'node_modules', 'asio', 'asio-repo', '.git', 'bin', 'obj'}
_FINGERPRINT_EXTS = {'.py', '.h', '.hpp', '.ts', '.js', '.cs', '.rs', '.toml', '.json'}


def generator_fingerprint():
    """Hash of the generator and the runtime files it copies into the output.

    The version string alone is not enough: editing a generator or a runtime
    file in a development checkout (or installing a patched copy) must
    invalidate previously generated output, otherwise a hash match skips
    generation and leaves stale code behind. Vendored ASIO is skipped because
    it is large and never changes with the generator.
    """
    global _GENERATOR_FINGERPRINT
    if _GENERATOR_FINGERPRINT is not None:
        return _GENERATOR_FINGERPRINT
    # The whole struct_frame package (every generator and runtime), not just this module's
    # directory.
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    hasher = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _FINGERPRINT_SKIP_DIRS)
        for filename in sorted(filenames):
            if os.path.splitext(filename)[1] not in _FINGERPRINT_EXTS:
                continue
            path = os.path.join(dirpath, filename)
            try:
                with open(path, 'rb') as handle:
                    content = handle.read()
            except OSError:
                continue
            hasher.update(os.path.relpath(path, root).replace(os.sep, '/').encode('utf-8'))
            # Normalise line endings so a CRLF checkout hashes like an LF one.
            hasher.update(content.replace(bytes([13, 10]), bytes([10])))
    _GENERATOR_FINGERPRINT = hasher.hexdigest()
    return _GENERATOR_FINGERPRINT


def _hash_line(hasher, text):
    hasher.update(f"{text}\n".encode('utf-8'))


def _hash_enum_entries(hasher, enum, indent):
    """Hash enum entries in declaration order (values *and* order matter)."""
    for entry_name, (value, _comments) in enum.data.items():
        marker = ""
        if enum.extensions_start is not None and value >= enum.extensions_start:
            marker = ":extension"
        _hash_line(hasher, f"{indent}{entry_name}={value}{marker}")


def compute_schema_hash(packages_dict):
    """
    Hash everything that determines the *structure* of the generated code:
    packages, enums, messages, field types/numbers/options and oneof variants.

    Field and oneof-variant declaration order is part of the hash: it defines
    the wire layout and (for ``field_order`` discriminators) the discriminator
    values, so reordering must invalidate cached output.  Packages, enums and
    messages are hashed by name because generated output lists them in a
    layout-independent (sorted, dependency-aware) order.
    """
    hasher = hashlib.sha256()
    for pkg_name in sorted(packages_dict.keys()):
        pkg = packages_dict[pkg_name]
        _hash_line(hasher, f"package:{pkg_name}")

        if pkg.package_id is not None:
            _hash_line(hasher, f"  pkgid:{pkg.package_id}")

        # Enums (sorted by name; entries in declaration order)
        for enum_name in sorted(pkg.enums.keys()):
            enum = pkg.enums[enum_name]
            _hash_line(hasher, f"  enum:{enum_name}")
            if enum.source_file:
                _hash_line(hasher, f"    source:{os.path.basename(enum.source_file)}")
            if enum.extensions_start is not None:
                _hash_line(hasher, f"    extensions_start:{enum.extensions_start}")
            _hash_enum_entries(hasher, enum, "    ")

        # Messages (sorted by name)
        for msg_name in sorted(pkg.messages.keys()):
            msg = pkg.messages[msg_name]
            _hash_line(hasher, f"  message:{msg_name}")
            if msg.source_file:
                _hash_line(hasher, f"    source:{os.path.basename(msg.source_file)}")
            if msg.id is not None:
                _hash_line(hasher, f"    msgid:{msg.id}")
            if msg.variable:
                _hash_line(hasher, "    variable:true")
            if msg.is_envelope:
                _hash_line(hasher, "    is_envelope:true")
            if msg.discriminator_mode:
                _hash_line(hasher, f"    discriminator:{msg.discriminator_mode}")
            if msg.extensions_start is not None:
                _hash_line(hasher, f"    extensions_start:{msg.extensions_start}")
            if msg.magic_bytes_override is not None:
                _hash_line(hasher, f"    magic_bytes:{msg.magic_bytes_override[0]},{msg.magic_bytes_override[1]}")
            if getattr(msg, 'legacy_name', None):
                # Changes the magic bytes of the messages that embed this one.
                _hash_line(hasher, f"    legacy_name:{msg.legacy_name}")

            # Message-scoped enums (sorted by name; entries in declaration order)
            for enum_name in sorted(msg.enums.keys()):
                enum = msg.enums[enum_name]
                _hash_line(hasher, f"    enum:{enum_name}")
                if enum.extensions_start is not None:
                    _hash_line(hasher, f"      extensions_start:{enum.extensions_start}")
                _hash_enum_entries(hasher, enum, "      ")

            # Fields in declaration order (== wire order)
            for field_name, field in msg.fields.items():
                _hash_line(hasher, "    " + _field_signature(field_name, field))

            # Oneofs in declaration order (== wire order); variants in declaration order
            for oneof_name in msg.oneofs:
                oneof = msg.oneofs[oneof_name]
                _hash_line(hasher, f"    oneof:{oneof_name}")
                if oneof.variable:
                    _hash_line(hasher, "      variable:true")
                if oneof.discriminator_mode and oneof.discriminator_mode != "auto":
                    _hash_line(hasher, f"      discriminator:{oneof.discriminator_mode}")
                if oneof.max_size_override is not None:
                    _hash_line(hasher, f"      max_size:{oneof.max_size_override}")
                if oneof.min_size_override is not None:
                    _hash_line(hasher, f"      min_size:{oneof.min_size_override}")
                if oneof.extensions_start is not None:
                    _hash_line(hasher, f"      extensions_start:{oneof.extensions_start}")
                for oneof_field_name, oneof_field in oneof.fields.items():
                    _hash_line(hasher, "      " + _field_signature(oneof_field_name, oneof_field))

    return hasher.hexdigest()


def _field_signature(field_name, field):
    info = f"field:{field_name}:{field.field_type}"
    if field.type_package:
        info += f":pkg={field.type_package}"
    if field.number is not None:
        info += f":number={field.number}"
    if field.is_array:
        info += ":array"
    if field.size_option is not None:
        info += f":size={field.size_option}"
    if field.max_size is not None:
        info += f":max_size={field.max_size}"
    if field.element_size is not None:
        info += f":element_size={field.element_size}"
    if field.flatten:
        info += ":flatten"
    if field.default is not None:
        info += f":default={field.default}"
    return info


def compute_documentation_hash(packages_dict):
    """
    Hash every comment that can reach generated output: file-level docs and
    the leading/trailing docs of packages' enums (and entries), messages,
    fields and oneofs.

    Kept separate from :func:`compute_schema_hash` so a comment-only edit is
    recognised as such (and still invalidates the generation cache).
    """
    hasher = hashlib.sha256()

    def hash_docs(label, comments):
        if comments:
            _hash_line(hasher, label)
            for comment in comments:
                _hash_line(hasher, "  " + json.dumps(comment))

    def hash_enum(label, enum):
        hash_docs(f"{label}:{enum.name}", enum.comments)
        for entry_name, (_value, comments) in enum.data.items():
            hash_docs(f"{label}:{enum.name}:{entry_name}", comments)

    for pkg_name in sorted(packages_dict.keys()):
        pkg = packages_dict[pkg_name]
        for index, block in enumerate(pkg.file_doc_blocks()):
            hash_docs(f"file:{pkg_name}:{index}", block)
        for enum_name in sorted(pkg.enums.keys()):
            hash_enum(f"enum:{pkg_name}", pkg.enums[enum_name])
        for msg_name in sorted(pkg.messages.keys()):
            msg = pkg.messages[msg_name]
            hash_docs(f"message:{pkg_name}:{msg_name}", msg.comments)
            for enum_name in sorted(msg.enums.keys()):
                hash_enum(f"enum:{pkg_name}:{msg_name}", msg.enums[enum_name])
            for field_name, field in msg.fields.items():
                hash_docs(f"field:{pkg_name}:{msg_name}:{field_name}", field.comments)
            for oneof_name in msg.oneofs:
                oneof = msg.oneofs[oneof_name]
                hash_docs(f"oneof:{pkg_name}:{msg_name}:{oneof_name}", oneof.comments)
                for field_name, field in oneof.fields.items():
                    hash_docs(f"field:{pkg_name}:{msg_name}:{oneof_name}:{field_name}", field.comments)

    return hasher.hexdigest()


def compute_generation_hash(args, packages_dict, name_overrides=None):
    """
    Compute a hash based on CLI parameters, struct-frame version, the parsed
    schema (structure) and the documentation comments.

    Comments are part of the key: they are emitted into generated code as
    docs, so editing one must regenerate the output.

    Args:
        args: Parsed argparse arguments
        packages_dict: Dictionary of parsed packages with their messages and enums
        name_overrides: Optional NameOverrides (their content is part of the key)

    Returns:
        str: SHA256 hash hex string
    """
    hasher = hashlib.sha256()

    # 1. Add struct-frame version
    version = get_version()
    _hash_line(hasher, f"version:{version}")
    _hash_line(hasher, f"generator:{generator_fingerprint()}")

    # 2. Add relevant CLI parameters (sorted for consistency)
    cli_params = {}
    for lang in LANG_KEYS:
        enabled = getattr(args, 'build_' + lang)
        cli_params['build_' + lang] = enabled
        cli_params[lang + '_path'] = output_path(args, lang) if enabled else None
    cli_params.update({
        'generate_tests': args.generate_tests,
        'catalog_path': args.catalog_path,
        'sdk': args.sdk,
        'sdk_embedded': args.sdk_embedded,
        'equality': args.equality,
        'csharp_namespace': args.csharp_namespace,
        'py_package': args.py_package if args.build_py else None,
        'no_packed': args.no_packed,
        'name_overrides': name_overrides.fingerprint() if name_overrides else None,
    })
    _hash_line(hasher, f"cli:{json.dumps(cli_params, sort_keys=True)}")

    # 3. Schema structure and 4. documentation, hashed separately and combined
    _hash_line(hasher, f"schema:{compute_schema_hash(packages_dict)}")
    _hash_line(hasher, f"docs:{compute_documentation_hash(packages_dict)}")

    # 5. Import graph: generated #include / import lines come from it, so
    # adding or removing an import changes the output even when no message does.
    imports = {name: sorted(deps) for name, deps in sorted(package_imports.items())}
    _hash_line(hasher, f"imports:{json.dumps(imports, sort_keys=True)}")

    return hasher.hexdigest()


def expected_outputs_exist(args):
    """True when every enabled output directory exists and is non-empty.

    The hash file lives next to one output directory, so a matching hash says
    nothing about the others: deleting e.g. the Python output must trigger
    regeneration instead of being skipped as "unchanged".
    """
    for lang in enabled_languages(args):
        path = output_path(args, lang)
        if not os.path.isdir(path):
            return False
        with os.scandir(path) as entries:
            if not any(entries):
                return False
    return True


def get_hash_file_path(args):
    """
    Determine the path for the hash file.

    Args:
        args: Parsed argparse arguments

    Returns:
        str: Path to the hash file
    """
    # Use explicit hash_path if provided, else the first enabled output path
    # (in LANGUAGES order), else the current directory.
    if args.hash_path is not None:
        hash_dir = args.hash_path
    else:
        langs = enabled_languages(args)
        hash_dir = output_path(args, langs[0]) if langs else "."

    return os.path.join(hash_dir, HASH_FILENAME)


def read_previous_hash(hash_file_path):
    """
    Read the previously stored generation hash.

    Args:
        hash_file_path: Path to the hash file

    Returns:
        str or None: The stored hash, or None if file doesn't exist
    """
    try:
        if os.path.exists(hash_file_path):
            with open(hash_file_path, 'r', encoding='utf-8') as f:
                return f.read().strip()
    except OSError:
        pass
    return None


def write_generation_hash(hash_file_path, hash_value):
    """
    Write the generation hash to file.

    Args:
        hash_file_path: Path to the hash file
        hash_value: Hash string to write
    """
    dirname = os.path.dirname(hash_file_path)
    if dirname and not os.path.exists(dirname):
        os.makedirs(dirname)

    with open(hash_file_path, 'w', encoding='utf-8') as f:
        f.write(hash_value)
