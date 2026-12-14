# sfparse: the struct-frame front end in TypeScript

A port of the compiler's front end in `src/struct_frame/schema/` (Python), used by the
language server. **Python is the reference**: when the two disagree, the TypeScript side
is wrong.

| TypeScript | Python | What |
|---|---|---|
| `lexer.ts` | `lexer.py` | tokens, comments (doc / private, inline), lexical errors |
| `parser.ts` | `parser.py` | syntax tree, comment placement, blank lines, syntax errors and recovery |
| `ast.ts` | `ast.py` | node shapes (same class names in `node`, same field names) |
| `diagnostics.ts` | `diagnostics.py` | `Diagnostic`, `DiagnosticSink`, `did_you_mean` (a port of `difflib.get_close_matches`) |
| `check.ts` | `lower.py` | the semantic checks lowering makes while it builds the compiler's model |
| `json.ts` | `tests/schema_corpus/generate.py` | the corpus JSON format |

Positions are 1-based lines and columns; columns and lengths count Unicode code points,
as in Python. The language server converts them to LSP's UTF-16 offsets.

## Parity

`tests/schema_corpus/` holds the shared corpus: every schema in the repository
(`valid/repo/`, copied at its repository path), syntax edge cases (`valid/syntax/`) and one
or more failing cases per diagnostic code (`invalid/`). Next to each `.sf` file,
`generate.py` records the Python syntax tree (`.ast.json`) and diagnostics (`.diag.json`).
`../__tests__/sfparse.test.ts` runs this port over the same files and compares exactly:
code, severity, message, line, column, length and hint, and the full tree including
comments and blank-line flags.

After changing the Python front end, a repository schema or a corpus case:

```bash
PYTHONPATH=src python tests/schema_corpus/generate.py --write   # refresh copies and expectations
npm test                                                       # in editors/vscode
```

`tests/test_schema_corpus.py` fails when the recorded files are stale and when a code the
Python front end can report has no invalid case.

## Diagnostic codes

The language server reports, with the compiler's codes, messages and positions:

| Stage | Codes |
|---|---|
| lexer | SF0101–SF0105 |
| parser | SF0201, SF0202, SF0301–SF0313, SF0320, SF0405 |
| lowering (`check.ts`) | SF0305, SF0321, SF0322, SF0330–SF0336, SF0340–SF0349, SF0350–SF0352, SF0360, SF0390, SF0401–SF0404, SF0407 |

That is every code the Python front end has. As in the compiler, the lowering checks run
only when the file has no syntax errors, imported files are read first (their constants
and declarations are visible), and a failing import stops them. SF0360 (import not found)
is not in the corpus because its hint names absolute directories. Not ported: the check
that one package keeps the same package id across files (the compiler prints it without
a code).

The compiler makes further checks later, in its model's `validate()` methods, and prints
them without an SF code. The editor reports the cheap, file-local ones under its own
codes (`EDITOR_CODES` in `check.ts`); they are not part of the corpus and run whenever the
file parses:

| Code | Check |
|---|---|
| `sf-unknown-type` | a field or variant type that is not a primitive, a nested enum or a declaration of this file or an imported one |
| `sf-duplicate-id` | two messages of the file with the same id |
| `sf-id-range` | a message id above 255 in a package with an id |
| `sf-name-collision` | an enum and a message (or struct) with the same name |

The server also adds `sf-legacy-syntax` (information) to files in the old proto-style
syntax, with the "Migrate legacy file" quick fix.
