"""The Python runtime that ships inside the struct-frame package, importable as a package.

The generator copies ``boilerplate/py`` next to generated code; tools that need the runtime
themselves (``struct-frame link-test``) import it from here instead of adding that directory
to ``sys.path``::

    from struct_frame.runtime import frame_profiles, system_node, link_test
"""

from .boilerplate.py import (  # noqa: F401
    frame_base,
    frame_headers,
    frame_profiles,
    latency,
    link_session,
    link_test,
    payload_types,
    sf_system,
    system_frames,
    system_node,
)
