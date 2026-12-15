# struct-frame Repository

struct-frame generates fixed-layout message types and framing code from one schema, written in
the struct-frame schema language (`.sf` files), for C, C++, Python, TypeScript, JavaScript, C#
and Rust, plus a GraphQL schema. Every runtime must put the same bytes on the wire.

Start with [CONTRIBUTING.md](../CONTRIBUTING.md); it is kept up to date and is the source of
truth for setup and the checks a change needs. The docs site sources are in
`docs/src/content/docs/`; the wire format is specified in `reference/conformance.md`.

## Setup

```bash
git clone --recurse-submodules https://github.com/mylonics/struct-frame.git
pip install -e ".[test]"       # generator (editable) + test dependencies
npm ci && (cd tests/ts && npm ci)
```

The full suite also uses gcc/g++ (C++20), the .NET 10 SDK and a Rust toolchain. Languages whose
toolchain is missing are skipped unless `--require-langs` lists them.

If an older struct-frame is installed from PyPI, make sure the checkout is what runs:
`python -c "import struct_frame; print(struct_frame.__file__)"` must point into `src/`. When not
using an editable install, run modules with `PYTHONPATH=src`.

## Generating code

```bash
struct-frame examples/generic_robot.sf --lang c,cpp,py,ts --out gen   # several languages
struct-frame examples/generic_robot.sf --build-py --py-path gen/py     # one language
struct-frame examples/generic_robot.sf --validate                      # check only
struct-frame diff old.sf new.sf                                        # wire compatibility
struct-frame migrate old.proto -i                                      # old proto-style syntax -> .sf
```

Options are kebab-case (`--build-c`, `--c-path`). `struct-frame --help` lists them all.

## Tests

```bash
python test_all.py                                   # generate, compile and test every available language
python test_all.py --require-langs c,cpp,py,ts,js    # fail instead of skipping a missing toolchain
python test_all.py --skip-lang csharp                # leave a language out
python tests/run_tests.py --check-tools              # which toolchains were found
python -m pytest tests                               # generator-level suites only (fast)
```

Other checks CI runs (see `.github/workflows/test.yml`):

```bash
python tests/check_determinism.py      # regenerating gives identical output
python tests/check_golden.py           # wire-format goldens
python tests/gen_test_coverage.py --check
python src/struct_frame/language_facts.py --check
python -m struct_frame.builtin --check
```

## Repository layout

```
src/struct_frame/
  compiler/                  CLI, parsing, model, validation, outputs, cache (generate.py re-exports it)
  *_gen.py                   the per-language generators
  schema/                    lexer, parser, lowering and printer for the .sf language
  language_facts.py          primitive types, attributes, limits (shared with the VS Code extension)
  builtin/sf_system.sf       built-in system messages (heartbeat, ping, link test)
  boilerplate/<lang>/        hand-written runtimes copied into the generated output
tests/                       run_tests.py (multi-language runner) + pytest suites (test_*.py)
  proto/                     test schemas (.sf, despite the directory name)
  generated/                 generator output used by the runner (not committed)
examples/                    example schemas and the basic C / Python / TypeScript programs
docs/                        Astro (Starlight) documentation site
editors/vscode/              VS Code extension and language server (own npm root)
wireshark/                   Lua dissector
```

## Rules that are easy to miss

- **JavaScript runtime** (`boilerplate/js/`) is compiled from `boilerplate/ts/`. Edit the
  TypeScript, then run `node_modules/.bin/tsc -p src/struct_frame/boilerplate/ts/tsconfig.cjs.json`.
- **Wire changes** need the known-answer vectors in `tests/test_known_answer.py` and the
  Conformance page updated, in every runtime.
- **Built-in schema or generator changes**: run `python -m struct_frame.builtin --write`.
- **Intended changes to generated output**: `python tests/ir_golden/ir_oracle.py --update`,
  then review the diff.
- **Repo schema edits**: `python tests/schema_corpus/generate.py --write` (the corpus holds copies).
- **Language facts** (types, attributes, limits): edit `language_facts.py`, run it with `--write`,
  and add hover text in `editors/vscode/server/src/docs.ts`.
- **New CLI options** need a row in `tests/coverage_spec.py` and the CLI reference page.
- **C** must build with `-std=c11 -Wall -Wextra -Werror -pedantic -Wconversion -Wsign-conversion
  -Wshadow` (C++ the same with `-std=c++20`); `tests/lint_generated.py` checks it.
- **CHANGELOG.md** is generated at release from commit messages; never edit it by hand. Use
  conventional commits (`feat:`, `fix:`, `feat!:` for breaking changes).
