# Changelog

Changes to the Struct Frame Language Support extension. Versions match the struct-frame
release with the same number.

## Unreleased

The extension now reads the struct-frame schema language (the syntax every schema uses
since the native-language release) instead of the old proto-style syntax.

- **Parser:** the language server uses a TypeScript port of the compiler's front end
  (`src/struct_frame/schema/`), checked against the compiler on a shared corpus of schemas
  (`tests/schema_corpus/`). Diagnostics carry the compiler's codes (`SF0101`–`SF0407`),
  messages, hints and exact positions. The old regex parser is gone.
- **Editor checks:** unknown field types, duplicate message ids, message ids out of range for a
  package with an id, and enum/message name collisions.
- **Completion, hover, definition, references, rename, outline and folding** work on the new
  syntax: message ids, attributes, sized types (`vector<T, N>`, `fixed_string<N>`, ...), short
  type names (`u8`, `f32`, ...), defaults, constants, extensions blocks and services.
- **Rename warning:** renaming a struct or message that other messages embed asks for
  confirmation, because a type's name feeds the magic bytes of every message that embeds it.
- **Migrate legacy file:** files in the old syntax get a notice and a quick fix that runs
  `struct-frame migrate` (new setting `structFrameLs.compilerCommand`).
- **Highlighting:** a new TextMate grammar for the struct-frame language, with token snapshot
  tests. The documentation site highlights ` ```sf ` blocks with the same grammar.
- **Quick fixes:** apply "did you mean" suggestions, add a free message id, give `string` or
  `bytes` a capacity, insert a missing `;`.
- **Requires VS Code 1.91 or newer** (was 1.75): the client moved to vscode-languageclient 12.
