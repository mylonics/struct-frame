"""Reading schema files (and their imports) into the model."""

import os
import re

import types

from struct_frame.compiler import model as _model
from struct_frame.compiler.state import file_to_package, package_imports, packages, pending_package_imports, processed_file
import sys

_LEGACY_MARKERS = re.compile(
    r"^\s*(?:option\s+[\w().]+\s*=|repeated\s+\w|syntax\s*=|message\s+\w+\s*\{)", re.M)
_COMMENTS_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)


def looks_like_legacy_syntax(text):
    """True for a schema written in the old proto-style syntax (``option``, ``repeated``,
    field numbers, messages without ``@id``)."""
    return bool(_LEGACY_MARKERS.search(_COMMENTS_RE.sub("", text)))


# This module's own object: lowering writes into *this* copy's model even when the
# package has been imported again under the same name (some tests evict sys.modules).


def _parse_native_file(text, filename, abs_filename, base_path, importing_package):
    """Parse and lower a file written in the struct-frame language."""
    from struct_frame.schema.parser import parse_text
    from struct_frame.schema.lower import lower_file
    tree, sink = parse_text(text, filename)
    ok = not sink.errors and lower_file(tree, sink, filename, abs_filename, base_path,
                                        importing_package, _lowering_target())
    for diag in sink.diagnostics:
        if diag.severity == "warning":
            print(diag.render(), file=sys.stderr)
        else:
            print(diag.render())
    return ok and not sink.errors


def parseFile(filename, base_path=None, importing_package=None):
    """Parse a schema file and, recursively, the files it imports.

    Args:
        filename: Path to the schema file to parse
        base_path: Base directory for resolving relative imports (defaults to filename's directory)
        importing_package: Name of the package that is importing this file (for tracking imports)

    Returns:
        bool: True if parsing succeeded, False otherwise
    """
    # Convert to absolute path for circular import detection
    abs_filename = os.path.abspath(filename)

    if not processed_file and not packages and not package_imports:
        file_to_package.clear()
        pending_package_imports.clear()

    # Avoid circular imports
    if abs_filename in processed_file:
        return True

    processed_file.append(abs_filename)

    # Set base path for resolving imports
    if base_path is None:
        base_path = os.path.dirname(abs_filename)

    try:
        with open(abs_filename, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        print(f"Error: Could not find file {filename}")
        return False
    except UnicodeDecodeError as e:
        print(f"Error: {filename} is not valid UTF-8: {e}")
        return False

    return _parse_native_file(text, filename, abs_filename, base_path, importing_package)


def validate_package_id(package_name, new_id, filename):
    """Validate package ID assignment.

    Args:
        package_name: Name of the package
        new_id: Package ID being assigned
        filename: File where the assignment occurs

    Returns:
        bool: True if valid, False if conflict detected
    """
    if isinstance(new_id, bool) or not isinstance(new_id, int):
        print(f"Error: Package '{package_name}' has invalid pkgid {new_id!r} in "
              f"{filename}: must be an integer in range 0-255")
        return False

    current_id = packages[package_name].package_id

    if current_id is not None:
        # Check if this is a conflicting value
        if current_id != new_id:
            print(
                f"Error: Package '{package_name}' has conflicting package IDs:")
            print(f"  Already defined as: {current_id}")
            print(f"  Trying to redefine as: {new_id} in {filename}")
            return False
        # Same value - this is OK (multiple files in same package)
    else:
        # First assignment
        packages[package_name].package_id = new_id
        packages[package_name].package_id_explicit = True

    return True


def apply_package_id_inheritance():
    """Apply package ID inheritance rules.

    After all files are parsed, if an imported package has no package ID,
    it inherits the package ID from the importing package.

    Returns:
        bool: True if successful, False if conflicts detected
    """
    # Iterate through import relationships
    for importing_pkg, imported_pkgs in package_imports.items():
        importing_pkg_id = packages[importing_pkg].package_id

        for imported_pkg in imported_pkgs:
            imported_pkg_id = packages[imported_pkg].package_id

            # If imported package has no ID, inherit from importing package
            if imported_pkg_id is None:
                if importing_pkg_id is not None:
                    # Inheritance: imported package gets the importing package's ID
                    packages[imported_pkg].package_id = importing_pkg_id
                    packages[imported_pkg].package_id_explicit = False
                # else: Neither package has an ID - this will be caught by validatePackages if needed
            # If both packages have IDs, they are validated separately
            # Note: Same package name with different IDs is caught by validate_package_id()
            # during parsing, not here

    return True


def _lowering_target():
    """What schema.lower builds into: this compiler's model classes and parse state.

    Built from the modules this one imported, not looked up at call time: tests evict and
    re-import ``struct_frame*`` modules, and the model must stay the one these functions use.
    """
    names = ("default_types", "_EntryDocs", "Package", "OneOf", "Message", "Field", "Enum",
             "DefaultRef", "Const")
    return types.SimpleNamespace(
        **{name: getattr(_model, name) for name in names},
        packages=packages, package_imports=package_imports, file_to_package=file_to_package,
        pending_package_imports=pending_package_imports, parseFile=parseFile,
        validate_package_id=validate_package_id)
