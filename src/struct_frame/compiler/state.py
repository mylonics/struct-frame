"""Parse state shared by the compiler: the packages read so far and the import graph.

The containers are cleared in place (reset_parse_state); modules and tests hold references."""

import os
from typing import Dict, List, Tuple

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from struct_frame.compiler.model import Package

packages: Dict[str, "Package"] = {}
processed_file: List[str] = []
required_file: List[str] = []
# Track which package imports which other packages: {importing_pkg: [imported_pkg1, imported_pkg2, ...]}
package_imports: Dict[str, List[str]] = {}
# Imports that could not be resolved when first seen because the target
# package had not been parsed yet: [(importing_pkg, imported_abs_path), ...]
pending_package_imports: List[Tuple[str, str]] = []
# Track the owning package for each parsed file so repeated imports can still
# contribute package-level edges even when parseFile short-circuits.
file_to_package: Dict[str, str] = {}

def reset_parse_state():
    """Forget every schema parsed so far, so ``main()`` can run more than once per process.

    The containers are cleared in place: other modules and the tests hold references to them.
    """
    packages.clear()
    processed_file.clear()
    required_file.clear()
    package_imports.clear()
    pending_package_imports.clear()
    file_to_package.clear()


# Settings read at call time (set them on this module: `state.ALLOW_RESERVED_PACKAGES = True`).
# Package names reserved for struct-frame's built-in schemas are rejected unless this is set
# (``python -m struct_frame.builtin`` sets it to compile them).
ALLOW_RESERVED_PACKAGES = False
# Runtimes ("boilerplate") copied next to the generated code; builtin points it at a filtered copy.
BOILERPLATE_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), 'boilerplate')
