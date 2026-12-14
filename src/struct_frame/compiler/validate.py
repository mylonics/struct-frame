"""Cross-package validation and the per-package wire hash."""

import os
import struct

from struct_frame.compiler import state as _state
from struct_frame.compiler.state import file_to_package, package_imports, packages, pending_package_imports
from struct_frame.compiler.model import Const
from struct_frame.compiler.parse import apply_package_id_inheritance

# Package names owned by struct-frame's built-in schemas (their generated code ships in the
# runtimes). ``python -m struct_frame.builtin`` sets state.ALLOW_RESERVED_PACKAGES to compile them.
RESERVED_PACKAGES = ('sf_system',)


# Name of the constant the generator adds to every package (see compute_wire_hash).
WIRE_HASH_CONST = 'WIRE_HASH'


def compute_wire_hash(pkg):
    """FNV-1a-32 fingerprint of a package's base wire contract.

    Covers the package id and, for every message with an id in effective-id order, the
    effective id, the magic bytes, the base payload size, the minimum payload size and the
    variable flag. Extension fields change none of these, so adding them keeps the hash;
    anything that breaks the wire between two builds changes it. Heartbeats carry it
    (``wire_hash``) so a node can tell that a peer was built from another schema.
    """
    h = 0x811C9DC5

    def feed(data):
        nonlocal h
        for byte in data:
            h = ((h ^ byte) * 0x01000193) & 0xFFFFFFFF

    pkg_id = pkg.package_id if pkg.package_id is not None else 0
    feed(bytes([pkg_id & 0xFF]))

    def effective_id(msg):
        return (pkg.package_id << 8) | msg.id if pkg.package_id is not None else msg.id

    for msg in sorted((m for m in pkg.messages.values() if m.id is not None), key=effective_id):
        min_size = getattr(msg, 'min_size', msg.base_size) if msg.variable else msg.base_size
        feed(struct.pack('<HBBIIB', effective_id(msg), msg.magic_bytes[0], msg.magic_bytes[1],
                         msg.base_size, min_size, 1 if msg.variable else 0))
    return h


def combine_wire_hashes(entries):
    """The wire hash of several packages together: FNV-1a-32 over each package's hash as a
    little-endian uint32, in order of package id and then name (no id counts as 0). One
    package's combined hash is its own, so a one-package node gives the same value either way.

    ``entries`` holds ``(package_id or None, name, wire_hash)``. Every runtime has the same
    helper (combine_wire_hashes, combineWireHashes, sf_combine_wire_hashes, WireHash.Combine),
    and the generated package root carries the value over the packages generated together.
    """
    entries = list(entries)
    if len(entries) == 1:
        return entries[0][2] & 0xFFFFFFFF
    h = 0x811C9DC5
    for _pkg_id, _name, wire_hash in sorted(entries, key=lambda e: (e[0] or 0, e[1])):
        for byte in struct.pack('<I', wire_hash & 0xFFFFFFFF):
            h = ((h ^ byte) * 0x01000193) & 0xFFFFFFFF
    return h


def combined_wire_hash(packages_dict):
    """WIRE_HASH of every package generated together (the umbrella / barrel / root value)."""
    return combine_wire_hashes((p.package_id, p.name, compute_wire_hash(p))
                               for p in packages_dict.values())


def add_wire_hash_consts(packages_dict):
    """Give every package a ``WIRE_HASH`` uint32 constant (after validation, so the magic
    bytes and sizes are known); the generators emit it like a declared constant."""
    for pkg in packages_dict.values():
        const = Const(pkg.name, WIRE_HASH_CONST, 'uint32', compute_wire_hash(pkg),
                      ["// Fingerprint of this package's wire contract (message ids, magic bytes, "
                       "sizes); heartbeats report it."])
        const.source_file = getattr(pkg, 'source_file', None)
        pkg.consts[WIRE_HASH_CONST] = const


def validate_packages(debug=False):
    """Validate all packages and enforce multi-package rules."""

    if not _state.ALLOW_RESERVED_PACKAGES:
        for name in packages:
            if name in RESERVED_PACKAGES:
                print(f"Error: package name '{name}' is reserved for struct-frame's built-in "
                      f"system messages; rename the package")
                return False

    for name, pkg in packages.items():
        # Validation runs before add_wire_hash_consts, so a WIRE_HASH here was declared.
        const = pkg.consts.get(WIRE_HASH_CONST)
        if const is not None:
            where = f"{const.source_file}:{const.line}: " if const.source_file and const.line else ""
            print(f"{where}Error: constant name '{WIRE_HASH_CONST}' is reserved in package "
                  f"'{name}': struct-frame generates it (the package's wire fingerprint); "
                  f"rename the constant")
            return False

    # Apply package ID inheritance first
    if not apply_package_id_inheritance():
        return False

    # Resolve deferred import edges now that all package/file mappings exist.
    for importing_pkg, imported_abs_path in pending_package_imports:
        imported_pkg = file_to_package.get(os.path.abspath(imported_abs_path))
        if imported_pkg and importing_pkg != imported_pkg:
            if importing_pkg not in package_imports:
                package_imports[importing_pkg] = []
            if imported_pkg not in package_imports[importing_pkg]:
                package_imports[importing_pkg].append(imported_pkg)

    # Reject package import cycles (A -> B -> A).
    visiting = set()
    visited = set()

    def dfs(pkg_name, stack):
        if pkg_name in visiting:
            cycle_start = stack.index(pkg_name)
            cycle = stack[cycle_start:] + [pkg_name]
            print("Error: circular package import detected: " + " -> ".join(cycle))
            return False
        if pkg_name in visited:
            return True

        visiting.add(pkg_name)
        stack.append(pkg_name)
        for dep in package_imports.get(pkg_name, []):
            if dep in packages and not dfs(dep, stack):
                return False
        stack.pop()
        visiting.remove(pkg_name)
        visited.add(pkg_name)
        return True

    for pkg_name in sorted(packages):
        if not dfs(pkg_name, []):
            return False

    # Reject duplicate explicit package IDs across compiled packages.
    seen_pkg_ids = {}
    for pkg_name in sorted(packages):
        pkg = packages[pkg_name]
        if pkg.package_id is None or not pkg.package_id_explicit:
            continue
        if pkg.package_id in seen_pkg_ids:
            other = seen_pkg_ids[pkg.package_id]
            print(
                f"Error: duplicate package ID {pkg.package_id} used by packages '{other}' and '{pkg_name}'")
            return False
        seen_pkg_ids[pkg.package_id] = pkg_name

    # Check if multiple packages exist
    if len(packages) > 1:
        # When multiple packages are being compiled, they must have package IDs
        packages_without_ids = [
            name for name, pkg in packages.items() if pkg.package_id is None]
        if packages_without_ids:
            print(f"Error: Multiple packages are being compiled, but the following packages do not have package IDs assigned:")
            for pkg_name in packages_without_ids:
                print(f"  - {pkg_name}")
            print(f"\nWhen compiling multiple packages, each package must have an id: 'package NAME @N;' where N is 0-255.")
            print(f"This ensures unique message IDs across all packages using the format: (package_id << 8) | msg_id")
            return False

    # Validate each package
    for key, value in packages.items():
        if not value.validate_package(packages, debug):
            print(f"Failed To Validate Package: {key}")
            return False

    # Reject effective message-ID collisions across packages. Packages that
    # inherit a pkgid from their importer share that pkgid, so msgid 5 in the
    # importer and msgid 5 in the inheriting package would both be 0x<pkgid>05.
    effective_ids = {}
    for pkg_name in sorted(packages):
        pkg = packages[pkg_name]
        for msg_name, msg in pkg.messages.items():
            if msg.id is None:
                continue
            effective = ((pkg.package_id << 8) | msg.id) if pkg.package_id is not None else msg.id
            if effective in effective_ids:
                other = effective_ids[effective]
                print(f"Error: message ID collision: {other} and {pkg_name}.{msg_name} both "
                      f"have effective ID 0x{effective:04X} "
                      f"(package ID {pkg.package_id}, msgid {msg.id}). Packages without their "
                      f"own id inherit their importer's, so give '{pkg_name}' an "
                      f"explicit pkgid or renumber the message.")
                return False
            effective_ids[effective] = f"{pkg_name}.{msg_name}"

    return True
