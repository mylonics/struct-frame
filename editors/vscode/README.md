# Struct Frame Language Support

VS Code language support for [struct-frame](https://github.com/mylonics/struct-frame) schema files (`.sf`).

The extension is developed in the struct-frame repository
([`editors/vscode`](https://github.com/mylonics/struct-frame/tree/main/editors/vscode)) and reads its
language rules (primitive types, containers, attributes, accepted values and limits) from the compiler itself.
Each extension version matches the struct-frame release with the same version number.

## Features

The language server parses schemas with a TypeScript port of the compiler's own front end
(`src/struct_frame/schema/`), so it reads the struct-frame language exactly as the compiler does
and reports the same errors, with the same codes and positions.

- **Syntax highlighting** for the struct-frame language: declarations, message ids, attributes,
  primitive and container types, defaults, doc comments and string escapes. Old proto-style
  keywords (`option`, `repeated`) are marked as deprecated. The same grammar highlights the
  ` ```sf ` blocks of the documentation.
- **Diagnostics** as you type: every syntax and declaration error of the compiler (`SF0101`–`SF0407`:
  unknown or misspelled attributes, sizes, defaults of the wrong type, duplicate names, enum values,
  extension blocks, reserved message ids such as `@0` or `@256`, ...), with the compiler's hints.
  On top of those, the editor checks unknown field types, duplicate message ids and message ids
  out of range for a package with an id.
- **Quick fixes**: apply a "did you mean" suggestion, add a free message id, give `string` a
  capacity, insert a missing `;`.
- **Migrate legacy file**: a file in the old proto-style syntax gets a notice and a quick fix that
  converts it with `struct-frame migrate` (see `structFrameLs.compilerCommand`). The edit can be undone.
- **Autocomplete** by context: declarations at the top level (`message` with the next free id),
  field types (primitives and their short names, `vector<T, N>`, `fixed_string<N>`, ..., and the
  structs, messages and enums of the file and its imports), attributes inside `[...]` for the
  declaration they belong to, discriminator modes, enum members and constants as defaults, constants
  as sizes, and import paths.
- **Hover** for types, containers, attributes, discriminator modes, keywords, message ids (with the
  wire id), enum entries, constants and oneofs (with the discriminator the compiler picks). With a
  `sf_compile.json` catalog it also shows message sizes, magic bytes and the generated files.
- **Go to definition** for types, constants and enum members (also across imports), import paths,
  and from a declaration into the generated code.
- **Find references** and **rename** for structs, messages, enums, constants and enum entries,
  across the workspace. Renaming a struct or message that other messages embed warns first: a
  type's name feeds the magic bytes of every message that embeds it, so the rename changes them.
- **Outline, folding and workspace symbols.**

## The struct-frame language

```sf
/// Robot telemetry.
package sensor_data @1;

const uint8 NAME_LEN = 16;

enum SensorStatus {
  OFFLINE = 0;
  ONLINE = 1;
  ERROR = 2;
}

struct Position {
  double lat;
  double lon;
}

message SensorReading @1 [variable, magic = [0xA3, 0x7F]] {
  SensorStatus           status = ONLINE;
  float                  value  = 0.0;
  fixed_string<NAME_LEN> name   = "unknown";
  vector<uint8, 200>     data;
  Position               pos;
  uint32                 timestamp;

  extensions {
    uint32 uptime_seconds;
  }
}

message Container @2 [variable] {
  oneof payload [discriminator = field_order] {
    SensorReading sensor;
    Position      position;
  }
}
```

- **Messages** have an id after `@` (1–65535, or 1–255 when the package has an id; the wire id is
  then `(package id << 8) | id`). The low byte of an id must be non-zero: id 0 carries struct-frame's
  system messages. **Structs** have no id and are only embedded.
- **Primitive types**: `uint8`/`u8`, `int8`/`i8`, `uint16`/`u16`, `int16`/`i16`, `uint32`/`u32`,
  `int32`/`i32`, `uint64`/`u64`, `int64`/`i64`, `float`/`f32`, `double`/`f64`, `bool`.
- **Sized types**: `fixed_string<N>` / `string<N>`, `fixed_bytes<N>` / `bytes<N>`, `array<T, N>` /
  `vector<T, N>` (short names `fstring`, `fbytes`, `arr`, `vec`). N is an integer or a constant.
- **Defaults** follow the field name: `uint32 retry_ms = 1000;`. **Attributes** go in `[...]`:
  `variable`, `envelope`, `magic` (messages), `flatten` (fields), `discriminator`, `variable`,
  `max_size`, `min_size` (oneofs), `idempotent` (rpcs).
- **Extensions** blocks hold fields, variants or enum entries added in a later revision.

The full reference is the
[Message Definitions](https://struct-frame.mylonics.com/basic-usage/message-definitions/) page.
Convert a schema in the old proto-style syntax with `struct-frame migrate FILE --in-place` (or the
quick fix).

## Settings

- `structFrameLs.compileConfigPath`: path to the `sf_compile.json` catalog the compiler writes
  (see `--catalog-path`). It can be relative to the workspace root or absolute. Default: `sf_compile.json`.
- `structFrameLs.compilerCommand`: the struct-frame command line, for example `struct-frame`
  (default) or `python -m struct_frame`. The "Migrate legacy file" action runs `<command> migrate -`
  on the file's text; it needs the `migrate` extra (`pip install "struct-frame[migrate]"`).

## Development

The extension's source is in the struct-frame repository. You need Node.js 22 or later.

```bash
cd editors/vscode
npm ci
npm test
```

To debug, open the `editors/vscode` folder in VS Code and press **F5** to start the Extension
Development Host.

The language tables come from `src/struct_frame/language_facts.py` through the generated
`server/src/facts/language-facts.json`. Never edit the JSON by hand. After changing the Python
tables, run `python src/struct_frame/language_facts.py --write` from the repository root, then add hover
text for any new name in `server/src/docs.ts`. The tests check that every name is documented and that
the server reports no errors on any schema in the repository that the compiler accepts.

The parser in `server/src/sfparse/` is a port of the compiler's Python front end and must match it
exactly: `npm test` compares it with the syntax trees and diagnostics that
`tests/schema_corpus/generate.py` records from Python (see `server/src/sfparse/README.md`). After
changing the Python front end or a schema in the repository, run
`PYTHONPATH=src python tests/schema_corpus/generate.py --write` from the repository root.

The highlighting tests tokenize `server/src/__tests__/fixtures/highlight.sf` with vscode-textmate and
compare the result with `highlight.tokens.json`; accept an intended grammar change with
`UPDATE_SNAPSHOTS=1 npm test`.

## License

MIT
