"""Command line: options, structframe.toml, and main()."""

import io
import os
import re
import contextlib
from struct_frame.naming import NameOverrides, NameOverrideError, validate_generated_names

import argparse
from struct_frame.compiler import state as _state
from struct_frame.compiler import model as _model
from struct_frame.compiler.state import packages, reset_parse_state
from struct_frame.compiler.languages import DEFAULT_PY_PACKAGE, LANGUAGES, LANG_KEYS, LANG_NAMES, _LANG_ALIASES, enabled_languages, output_path
from struct_frame.compiler.model import _did_you_mean
from struct_frame.compiler.cache import compute_generation_hash, expected_outputs_exist, get_hash_file_path, get_version, prune_stale_outputs, read_previous_hash, write_generation_hash
from struct_frame.compiler.parse import parseFile
from struct_frame.compiler.validate import add_wire_hash_consts, validate_packages
from struct_frame.compiler.outputs import _BOILERPLATE_EXCLUDES, _GENERATION_ORDER, _SDK_LANGS, _generate_language, check_python_package_names, copy_all_files, copy_sdk_files, language_model, normalize_output_order, printPackages, rust_crate_files, write_if_changed
from struct_frame.compiler.catalog import generate_lsp_file_strings
import sys

# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

DEFAULT_OUT = 'generated'
CONFIG_FILENAME = 'structframe.toml'

# Options whose values are paths. Relative paths in a config file are resolved against the
# directory of that file, so a build can run from anywhere.
_PATH_DESTS = frozenset({'filename', 'out', 'catalog_path', 'hash_path', 'name_overrides'}
                        | {lang + '_path' for lang in LANG_KEYS})


class ConfigError(Exception):
    """A structframe.toml file could not be read or contains an unknown or mistyped key."""


def _add_option(group, name, **kwargs):
    """Register ``--kebab-name`` plus the historical ``--snake_name`` spelling.

    Both set the same destination; only the kebab-case form is listed in ``--help``.
    """
    kebab = '--' + name.replace('_', '-')
    group.add_argument(kebab, dest=name, **kwargs)
    snake = '--' + name
    if snake != kebab:
        hidden = dict(kwargs, help=argparse.SUPPRESS, default=argparse.SUPPRESS)
        group.add_argument(snake, dest=name, **hidden)


def build_parser():
    """Return the argument parser for code generation (``diff`` has its own parser)."""
    parser = argparse.ArgumentParser(
        prog='struct-frame',
        usage=('%(prog)s [options] [SCHEMA]\n'
               '       %(prog)s diff OLD NEW [options]\n'
               '       %(prog)s migrate FILE... [options]\n'
               '       %(prog)s fmt FILE... [options]\n'
               '       %(prog)s link-test {latency,throughput,integrity,serve,monitor} URL [options]'),
        description='Generate message code and framing runtimes from a struct-frame schema (.sf).',
        epilog=('examples:\n'
                '  struct-frame robot.sf --lang c,py --out build/gen\n'
                '  struct-frame robot.sf --build-cpp --cpp-path firmware/gen\n'
                '  struct-frame robot.sf --validate\n'
                '  struct-frame                      (reads ./structframe.toml)\n'
                '  struct-frame diff old.sf new.sf   (wire-compatibility check; see '
                '"struct-frame diff --help")\n'
                '  struct-frame migrate old.sf -i    (convert a schema from the old '
                'proto-style syntax)\n'
                '  struct-frame fmt robot.sf -i      (reformat a schema)\n'
                '  struct-frame link-test latency tcp://10.0.0.5:9000   (measure a live link; see '
                '"struct-frame link-test --help")\n\n'
                'Older snake_case spellings of every option (--build_c, --c_path, ...) are '
                'still accepted.'),
        formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument('filename', nargs='?', default=None, metavar='SCHEMA',
                        help='Schema file to compile; its imports are followed. Optional when a '
                             'config file names it.')
    parser.add_argument('--version', action='version', version=f'%(prog)s {get_version()}')

    langs = parser.add_argument_group('languages')
    langs.add_argument('--lang', action='append', default=None, metavar='LANGS',
                       help=f'Comma-separated languages to generate: {", ".join(LANG_KEYS)} or '
                            'all. May be repeated.')
    for lang, name in LANGUAGES:
        _add_option(langs, 'build_' + lang, action='store_true', help=f'Generate {name}')

    out = parser.add_argument_group('output locations')
    out.add_argument('--out', default=None, metavar='DIR',
                     help=f'Root output directory: each language is written to DIR/<lang> unless '
                          f'its --<lang>-path is given (default: {DEFAULT_OUT})')
    for lang, name in LANGUAGES:
        _add_option(out, lang + '_path', default=None, metavar='DIR',
                    help=f'Output directory for {name} (default: OUT/{lang})')
    _add_option(out, 'catalog_path', default=None, metavar='DIR',
                help='Directory for the editor type catalog sf_compile.json (default: the '
                     'directory shared by the enabled outputs)')
    _add_option(out, 'hash_path', default=None, metavar='DIR',
                help='Directory for the generation hash .structframe.hash (default: the first '
                     'enabled output directory)')

    gen = parser.add_argument_group('generated code')
    _add_option(gen, 'sdk', action='store_true',
                help='Also copy the SDK (transports, message router) for C++, Python, '
                     'TypeScript and JavaScript')
    _add_option(gen, 'sdk_embedded', action='store_true',
                help='Copy the embedded C++ SDK only (serial transport, no ASIO). Other '
                     'languages receive the full SDK')
    _add_option(gen, 'equality', action='store_true',
                help='Generate equality operators/methods for messages')
    _add_option(gen, 'generate_tests', action='store_true',
                help='Generate round-trip test programs with dummy values for every message')
    _add_option(gen, 'no_packed', action='store_true',
                help='Treat every message as variable so C/C++ encode field by field instead of '
                     'relying on packed struct layout (for targets without struct packing)')
    _add_option(gen, 'csharp_namespace', default='StructFrame', metavar='NS',
                help='Root namespace for generated C# code (default: StructFrame)')
    _add_option(gen, 'py_package', default=DEFAULT_PY_PACKAGE, metavar='NAME',
                help=f'Python package that holds the generated modules and the runtime, '
                     f'created inside the Python output directory (default: {DEFAULT_PY_PACKAGE})')
    _add_option(gen, 'name_overrides', default=None, metavar='FILE',
                help=('JSON file with explicit per-language name overrides, e.g. '
                      '{"csharp": {"BleMCuHost": "BleMcuHost"}}. Keys are source names '
                      '(Message, Message.field, Message.oneof.variant, Enum.ENTRY, ...), '
                      'optionally package-qualified; "all" applies to every language. '
                      'Wire layout is unaffected.'))

    run = parser.add_argument_group('run control')
    run.add_argument('--validate', action='store_true',
                     help='Check the schema (against every language unless some are selected) '
                          'without writing files')
    run.add_argument('--force', action='store_true',
                     help='Regenerate even when the schema, options and generator are unchanged, '
                          'and rewrite every output file (by default a file whose content is '
                          'unchanged apart from the struct-frame version is left untouched)')
    run.add_argument('--config', default=None, metavar='FILE',
                     help=f'Read options from a TOML file (default: ./{CONFIG_FILENAME} when no '
                          f'SCHEMA is given). Command-line options override it.')
    run.add_argument('-q', '--quiet', action='store_true',
                     help='Print only warnings and errors')
    run.add_argument('--debug', action='store_true',
                     help='Print the parsed model and cache decisions')
    return parser


def _option_dests(parser):
    """Map every option spelling (without dashes, '-' and '_' both accepted) to its dest."""
    dests = {'schema': 'filename'}
    for action in parser._actions:
        for opt in action.option_strings:
            if opt.startswith('--'):
                key = opt[2:].replace('-', '_')
                dests[key] = action.dest
    for key in ('help', 'version', 'config'):
        dests.pop(key, None)
    return dests


def load_config(path, parser):
    """Read a structframe.toml file into ``{dest: value}`` for ``parser.set_defaults``.

    Keys are the long option names (``lang``, ``out``, ``c-path``, ``equality``, ...) plus
    ``schema``; ``-`` and ``_`` are interchangeable. Relative paths are resolved against the
    file's directory.
    """
    try:
        import tomllib
    except ModuleNotFoundError:  # Python < 3.11
        try:
            import tomli as tomllib
        except ModuleNotFoundError:
            raise ConfigError(f"{path}: reading TOML needs Python 3.11+ or the 'tomli' package "
                              "(pip install tomli)") from None
    try:
        with open(path, 'rb') as f:
            data = tomllib.load(f)
    except OSError as err:
        raise ConfigError(f"{path}: {err.strerror or err}") from None
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"{path}: {err}") from None

    dests = _option_dests(parser)
    flags = {a.dest for a in parser._actions if isinstance(a, argparse._StoreTrueAction)}
    base = os.path.dirname(os.path.abspath(path))
    result = {}
    for key, value in data.items():
        norm = key.replace('-', '_')
        dest = dests.get(norm)
        if dest is None:
            hint = _did_you_mean(norm, [k.replace('_', '-') for k in dests])
            raise ConfigError(f"{path}: unknown key '{key}'{hint}")
        if dest == 'lang':
            if isinstance(value, str):
                value = [value]
            if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                raise ConfigError(f"{path}: '{key}' must be a string or a list of strings")
            value = [','.join(value)]
        elif dest in flags:
            if not isinstance(value, bool):
                raise ConfigError(f"{path}: '{key}' must be true or false")
        else:
            if not isinstance(value, str):
                raise ConfigError(f"{path}: '{key}' must be a string")
            if dest in _PATH_DESTS and not os.path.isabs(value):
                value = os.path.normpath(os.path.join(base, value))
        result[dest] = value
    return result


def _default_catalog_dir(args, default_langs):
    """Where sf_compile.json goes when --catalog-path is not given.

    The directory shared by the enabled outputs (``generated/`` for the default layout,
    ``OUT`` with ``--out``). When the outputs share nothing narrower than the working
    directory, the first output directory is used instead of writing into the working
    directory.
    """
    langs = enabled_languages(args)
    if args.out is not None:
        return args.out
    if not langs or all(lang in default_langs for lang in langs):
        return DEFAULT_OUT + '/'
    dirs = [os.path.abspath(DEFAULT_OUT if lang in default_langs else output_path(args, lang))
            for lang in langs]
    try:
        common = os.path.commonpath(dirs)
    except ValueError:  # different drives
        common = None
    cwd = os.path.abspath(os.getcwd())
    if common is None or common == cwd or cwd.startswith(common.rstrip(os.sep) + os.sep):
        return output_path(args, langs[0])
    return common


def resolve_args(parser, args):
    """Apply --lang and --out, and fill in default paths. Reports usage errors via parser."""
    for value in args.lang or []:
        for item in value.split(','):
            item = item.strip().lower()
            if not item:
                continue
            if item == 'all':
                for lang in LANG_KEYS:
                    setattr(args, 'build_' + lang, True)
                continue
            lang = _LANG_ALIASES.get(item, item)
            if lang not in LANG_KEYS:
                parser.error(f"unknown language '{item}' in --lang "
                             f"(choose from {', '.join(LANG_KEYS)}, all)")
            setattr(args, 'build_' + lang, True)

    default_langs = set()
    for lang in LANG_KEYS:
        if output_path(args, lang) is None:
            if args.out is None:
                # Same spelling as before --out existed, so the generation hash is unchanged.
                path = f'{DEFAULT_OUT}/{lang}/'
                default_langs.add(lang)
            else:
                path = os.path.join(args.out, lang)
            setattr(args, lang + '_path', path)
    if args.catalog_path is None:
        args.catalog_path = _default_catalog_dir(args, default_langs)
    return args


def parse_args(parser, argv):
    """Parse argv, merging a config file (explicit --config, or ./structframe.toml when no
    schema is given) underneath the command line."""
    args = parser.parse_args(argv)
    config_path = args.config
    if config_path is None and args.filename is None and os.path.isfile(CONFIG_FILENAME):
        config_path = CONFIG_FILENAME
    if config_path is not None:
        parser.set_defaults(**load_config(config_path, parser))
        args = parser.parse_args(argv)
    return resolve_args(parser, args)


# Kept for code that imported the module-level parser.
parser = build_parser()





SCHEMA_DIFF_COMMANDS = ('diff', 'schema-diff')
SCHEMA_TOOL_COMMANDS = ('migrate', 'fmt')


def main(argv=None):
    """Run the command line. ``argv`` defaults to ``sys.argv[1:]``; returns the exit status.

    Can be called repeatedly from Python, e.g. ``main(["robot.sf", "--lang", "py"])``.
    """
    argv = list(sys.argv[1:] if argv is None else argv)

    # ``struct-frame diff OLD NEW``: wire-compatibility check between two
    # schema revisions. A schema file that happens to be named "diff" still
    # generates code as before.
    # Leading global flags (currently only --debug) may precede the subcommand.
    lead = 0
    while lead < len(argv) and argv[lead] == '--debug':
        lead += 1
    if (lead < len(argv) and argv[lead] in SCHEMA_DIFF_COMMANDS
            and not os.path.isfile(argv[lead])):
        from struct_frame import schema_diff
        return schema_diff.main(argv[lead + 1:])
    if lead < len(argv) and argv[lead] == 'link-test' and not os.path.isfile(argv[lead]):
        from struct_frame import link_cli
        return link_cli.link_main(argv[lead + 1:])
    if (lead < len(argv) and argv[lead] in SCHEMA_TOOL_COMMANDS
            and not os.path.isfile(argv[lead])):
        from struct_frame.schema import cli as schema_cli
        tool = {'migrate': schema_cli.migrate_main, 'fmt': schema_cli.fmt_main}[argv[lead]]
        return tool(argv[lead + 1:])

    reset_parse_state()
    cli = build_parser()
    try:
        args = parse_args(cli, argv)
    except ConfigError as err:
        print(f"struct-frame: error: {err}", file=sys.stderr)
        return 2

    if not args.filename:
        cli.error(f"no schema given: pass SCHEMA, or set 'schema' in {CONFIG_FILENAME}")
    langs = enabled_languages(args)
    if not args.validate and not langs:
        cli.error("no language selected: use --lang (e.g. --lang c,py) or --build-<lang>")

    def info(*items):
        if not args.quiet:
            print(*items)

    # Diagnostics from parsing and validation are errors when they fail: send them to
    # stderr so scripts and CI can separate them from normal output. On success the
    # buffered output (warnings, --debug detail) is replayed to stdout unchanged.
    parse_log = io.StringIO()
    with contextlib.redirect_stdout(parse_log):
        parsed_ok = parseFile(args.filename)
    if not parsed_ok:
        sys.stderr.write(parse_log.getvalue())
        print("Parsing failed", file=sys.stderr)
        return 1
    sys.stdout.write(parse_log.getvalue())

    # If --no_packed is set, mark every message as variable BEFORE validation so
    # that min_size and other variable-related metadata is computed correctly.
    # This causes serialization to be performed field-by-field instead of relying
    # on packed memory layout.
    if args.no_packed:
        for pkg in packages.values():
            for msg in pkg.messages.values():
                msg.variable = True
        if args.debug:
            print("--no_packed: all messages marked as variable")

    if args.validate:
        info("Running in validate mode - no files will be generated")

    valid = False
    validate_log = io.StringIO()
    try:
        with contextlib.redirect_stdout(validate_log):
            valid = validate_packages(args.debug)
    except RecursionError:
        sys.stderr.write(validate_log.getvalue())
        print(
            f'Recursion Error. Messages most likely have a cyclical dependancy. Check Message: {_model.current_error_message} and Field: {_model.current_error_field}',
            file=sys.stderr)
        return 1

    if not valid:
        sys.stderr.write(validate_log.getvalue())
        print("Validation failed", file=sys.stderr)
        return 1
    sys.stdout.write(validate_log.getvalue())

    add_wire_hash_consts(packages)
    normalize_output_order()

    if 'py' in langs or (args.validate and not langs):
        py_errors = check_python_package_names(args.py_package, args.generate_tests)
        if py_errors:
            for message in py_errors:
                print(f"Error: {message}", file=sys.stderr)
            return 1

    name_overrides = None
    try:
        if args.name_overrides:
            name_overrides = NameOverrides.load(args.name_overrides)
            name_overrides.validate(packages)
        # Nothing selected in validate mode: validate against every target so a schema
        # that passes here cannot fail later when a language is enabled.
        target_languages = langs if langs else list(LANG_KEYS)
        validate_generated_names(packages, target_languages, name_overrides)
    except NameOverrideError as err:
        # Located errors read "path:line: error: ..." (the form editors and CI annotate).
        text = str(err)
        located = re.match(r"^(.+?:\d+: )(.*)$", text, re.S)
        print(f"{located.group(1)}error: {located.group(2)}" if located else f"Error: {text}",
              file=sys.stderr)
        return 1

    if args.validate:
        info("Validation successful")
        if args.debug:
            printPackages()
        return 0

    # Compute generation hash and check if regeneration is needed
    current_hash = compute_generation_hash(args, packages, name_overrides)
    hash_file_path = get_hash_file_path(args)
    previous_hash = read_previous_hash(hash_file_path)

    if not args.force and previous_hash == current_hash and expected_outputs_exist(args):
        info("Generation skipped: no changes detected (hash matches previous generation)")
        info(f"  Hash file: {hash_file_path}")
        info("  Use --force to regenerate anyway")
        return 0

    if args.debug:
        if previous_hash is None:
            print(f"No previous hash found at {hash_file_path}")
        elif previous_hash != current_hash:
            print(f"Hash changed: {previous_hash[:16]}... -> {current_hash[:16]}...")

    files = {}
    for lang in _GENERATION_ORDER:
        if lang in langs:
            with language_model(lang, name_overrides):
                files.update(_generate_language(lang, output_path(args, lang), args))

    # Editor type catalog (single language-agnostic JSON file). Key order matters for
    # byte-identical output.
    catalog_order = ('c', 'cpp', 'ts', 'js', 'py', 'gql', 'csharp', 'rust')
    build_flags = {lang: lang in langs for lang in catalog_order}
    paths = {lang: output_path(args, lang) for lang in catalog_order}
    files.update(generate_lsp_file_strings(args.catalog_path, build_flags, paths, name_overrides,
                                           py_package=args.py_package))

    # Delete files this schema generated last time but no longer produces (renamed or removed
    # messages and packages). Other schemas' outputs in the same directory are left alone.
    shared_dirs = {}
    for lang in catalog_order:
        if lang in langs:
            shared_dirs.setdefault(os.path.abspath(paths[lang]), []).append(lang)
    for lang in catalog_order:
        if lang not in langs:
            continue
        out_dir = paths[lang]
        scope = "+".join(sorted(shared_dirs[os.path.abspath(out_dir)]))
        removed = prune_stale_outputs(out_dir, args.filename, files.keys(), scope)
        for path in removed:
            info(f"Removed stale output {path}")
        if lang == 'rust' and removed:
            with language_model('rust', name_overrides):
                files.update(rust_crate_files(
                    out_dir, [p.name for p in packages.values()], args.generate_tests))

    # Files whose content is unchanged (apart from the struct-frame version in their header
    # comment) are not rewritten, so build systems do not recompile what includes them.
    unchanged = 0
    for filename, filedata in files.items():
        if not write_if_changed(filename, filedata, force=args.force):
            unchanged += 1
            if args.debug:
                print(f"Unchanged: {filename}")

    # Copy the runtime next to the generated code (for Python, into the generated package).
    # The SDK is handled below.
    def runtime_dir(lang):
        if lang == 'py':
            return os.path.join(output_path(args, lang), args.py_package)
        return output_path(args, lang)

    for lang in _GENERATION_ORDER:
        if lang in langs and lang in _BOILERPLATE_EXCLUDES:
            copy_all_files(os.path.join(_state.BOILERPLATE_ROOT, lang), runtime_dir(lang),
                           _BOILERPLATE_EXCLUDES[lang], force=args.force)

    if args.sdk or args.sdk_embedded:
        embedded_only = args.sdk_embedded and not args.sdk
        if args.sdk_embedded:
            ignoring = ", ".join(LANG_NAMES[lang] for lang in ('ts', 'js', 'py') if lang in langs)
            if ignoring:
                print(f"Note: --sdk_embedded only trims the C++ SDK; the full {ignoring} SDK is "
                      f"copied (those SDKs have no heavyweight dependency to leave out).",
                      file=sys.stderr)
        for lang in _GENERATION_ORDER:
            if lang in langs and lang in _SDK_LANGS:
                # ASIO is only included for C++ when the full SDK is requested.
                copy_sdk_files(lang, os.path.join(_state.BOILERPLATE_ROOT, lang),
                               runtime_dir(lang), embedded_only,
                               include_asio=args.sdk and not args.sdk_embedded,
                               force=args.force)

    write_generation_hash(hash_file_path, current_hash)
    if args.debug:
        print(f"Generation hash written to {hash_file_path}")
        printPackages()
    if unchanged:
        info(f"{len(files) - unchanged} generated file(s) written, {unchanged} unchanged "
             f"(use --force to rewrite them)")
    info("Struct Frame successfully completed")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
