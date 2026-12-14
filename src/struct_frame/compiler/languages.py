"""Output languages and where each one is written."""



LANGUAGES = (
    ('c', 'C'), ('cpp', 'C++'), ('py', 'Python'), ('ts', 'TypeScript'),
    ('js', 'JavaScript'), ('csharp', 'C#'), ('gql', 'GraphQL'), ('rust', 'Rust'),
)
LANG_KEYS = tuple(key for key, _ in LANGUAGES)
LANG_NAMES = dict(LANGUAGES)
# Extra spellings accepted by --lang.
_LANG_ALIASES = {
    'python': 'py', 'typescript': 'ts', 'javascript': 'js', 'c++': 'cpp', 'cxx': 'cpp',
    'cs': 'csharp', 'c#': 'csharp', 'dotnet': 'csharp', 'graphql': 'gql', 'rs': 'rust',
}


def enabled_languages(args):
    """Languages selected on the command line, in LANGUAGES order."""
    return [lang for lang in LANG_KEYS if getattr(args, 'build_' + lang)]


def output_path(args, lang):
    """Resolved output directory for one language."""
    return getattr(args, lang + '_path')


# Python output: one importable package holding the runtime and a module per schema
# package (PY_PATH/<py-package>/...). Its name must not be `struct_frame`, the
# generator's own package.
DEFAULT_PY_PACKAGE = 'structframe'
# Modules of the Python runtime inside that package; schema packages cannot reuse them.
PY_RUNTIME_MODULES = ('frame_base', 'frame_headers', 'payload_types', 'frame_profiles',
                      'struct_frame_sdk', 'system_frames', 'system_node', 'latency', 'link_test',
                      'link_session')


# Generation hash file name
