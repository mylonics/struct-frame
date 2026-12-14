// End-to-end tests of the language server over stdio: diagnostics, hover, completion,
// definition, references, rename (with the magic-bytes warning), symbols, folding and the
// "Migrate legacy file" code action.
import assert = require('node:assert/strict');
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import test = require('node:test');
import { EXTENSION_ROOT, REPO_ROOT, startServer, Diagnostic, LspClient } from './lspClient';

const example = (name: string): string => resolve(EXTENSION_ROOT, 'examples', name);

/** `// EXPECT: <code>` comments in a fixture: line number -> expected diagnostic code. */
function expectations(filePath: string): Map<number, string> {
  const expected = new Map<number, string>();
  readFileSync(filePath, 'utf8').split('\n').forEach((line, index) => {
    const match = line.match(/\/\/\s*EXPECT:\s*(.+?)\s*$/);
    if (match) expected.set(index, match[1]);
  });
  return expected;
}

/** LSP position of the *nth* occurrence of *needle* in *text* (plus *offset* characters). */
function at(text: string, needle: string, offset = 0, nth = 1): { line: number; character: number } {
  const lines = text.split('\n');
  let seen = 0;
  for (let line = 0; line < lines.length; line++) {
    let from = 0;
    for (;;) {
      const i = lines[line].indexOf(needle, from);
      if (i < 0) break;
      if (++seen === nth) return { line, character: i + offset };
      from = i + 1;
    }
  }
  throw new Error(`'${needle}' not found`);
}

async function hoverText(client: LspClient, uri: string, position: { line: number; character: number }): Promise<string> {
  const hover = await client.request('textDocument/hover', { textDocument: { uri }, position });
  return (hover.result as { contents: { value: string } } | null)?.contents.value ?? '';
}

async function completionLabels(client: LspClient, uri: string, position: { line: number; character: number }): Promise<string[]> {
  const result = await client.request('textDocument/completion', { textDocument: { uri }, position });
  return ((result.result ?? []) as Array<{ label: string }>).map(item => item.label);
}

const scratch = (): string => mkdtempSync(join(tmpdir(), 'sf-lsp-'));

test('publishes the compiler diagnostics for schema fixtures', async () => {
  const client = await startServer();
  try {
    const clean = await client.open(example('example.sf'));
    assert.deepEqual(clean.diagnostics.map(d => d.message), []);

    const fixture = example('validation-fixtures.sf');
    const { diagnostics } = await client.open(fixture);
    const onLine = (line: number): Diagnostic[] => diagnostics.filter(d => d.range.start.line === line);
    for (const [line, code] of expectations(fixture)) {
      assert.ok(onLine(line).some(d => d.code === code),
        `line ${line + 1}: expected ${code}, got ${JSON.stringify(onLine(line).map(d => `${d.code} ${d.message}`))}`);
    }
    const unexpected = diagnostics.filter(d => !expectations(fixture).has(d.range.start.line));
    assert.deepEqual(unexpected.map(d => `${d.range.start.line + 1}: ${d.code} ${d.message}`), []);

    // Exact range of the unknown constant, and the did-you-mean hint in the message.
    const text = readFileSync(fixture, 'utf8');
    const unknownConst = diagnostics.find(d => d.code === 'SF0402')!;
    const start = at(text, 'LNE');
    assert.deepEqual(unknownConst.range, { start, end: { line: start.line, character: start.character + 3 } });
    assert.match(unknownConst.message, /hint: did you mean 'LEN'\?/);
    assert.equal(diagnostics.find(d => d.code === 'SF0330')?.severity, 1);
  } finally {
    client.close();
  }
});

test('syntax errors are reported with the parser codes and UTF-16 columns', async () => {
  const client = await startServer();
  try {
    const file = join(scratch(), 'broken.sf');
    const text = 'package p;\n\nmessage M @1 {\n  /* 🚀🚀 */ uint8 a\n  uint8 b;\n}\n';
    const { diagnostics } = await client.openText(file, text);
    assert.equal(diagnostics.length, 1);
    assert.equal(diagnostics[0].code, 'SF0202');
    // Reported at the end of 'a': the two rockets are two UTF-16 units each.
    assert.deepEqual(diagnostics[0].range.start, { line: 3, character: '  /* 🚀🚀 */ uint8 a'.length });

    const legacy = await client.openText(join(scratch(), 'legacy.sf'), 'package p;\n\nmessage M {\n  option msgid = 1;\n  uint8 a = 1;\n}\n');
    assert.ok(legacy.diagnostics.some(d => d.code === 'sf-legacy-syntax'), JSON.stringify(legacy.diagnostics));
    assert.ok(legacy.diagnostics.some(d => d.code === 'SF0307' || d.code === 'SF0301'));
  } finally {
    client.close();
  }
});

test('hover follows the language facts and the declarations', async () => {
  const client = await startServer();
  try {
    const file = example('example.sf');
    const text = readFileSync(file, 'utf8');
    const { uri } = await client.open(file);
    assert.match(await hoverText(client, uri, at(text, 'float value', 1)), /\*\*float\*\* \(primitive type\)/);
    assert.match(await hoverText(client, uri, at(text, 'fixed_string<16>', 2)), /exactly N bytes of UTF-8 text/);
    assert.match(await hoverText(client, uri, at(text, 'vector<uint8', 1)), /count prefix/);
    assert.match(await hoverText(client, uri, at(text, '[variable]', 2)), /\*\*variable\*\* \*\(message attribute\)\*/);
    assert.match(await hoverText(client, uri, at(text, 'magic =', 1)), /\*\*magic\*\* \*\(message attribute\)\*/);
    assert.match(await hoverText(client, uri, at(text, 'field_order', 2)), /discriminator mode/);
    const typeHover = await hoverText(client, uri, at(text, 'DeviceStatus device;', 2));
    assert.match(typeHover, /\*\*message DeviceStatus\*\*/);
    assert.match(typeHover, /message DeviceStatus @3/);
    assert.match(await hoverText(client, uri, at(text, '= ONLINE', 3)), /SensorStatus\.ONLINE\*\* = 1/);
    assert.match(await hoverText(client, uri, at(text, '@2', 1)), /wire id 0x0102/);
    assert.match(await hoverText(client, uri, at(text, 'oneof payload', 7)), /discriminator: `auto` → `msgid`/);
    assert.match(await hoverText(client, uri, at(text, 'extensions {', 2)), /\*\*extensions\*\* \*\(keyword\)\*/);
  } finally {
    client.close();
  }
});

test('completion offers types, attributes, values and declarations by context', async () => {
  const client = await startServer();
  try {
    const file = example('example.sf');
    const text = readFileSync(file, 'utf8');
    const { uri } = await client.open(file);
    const lines = text.split('\n');
    const edit = async (line: number, replacement: string): Promise<void> => {
      const next = lines.map((l, i) => (i === line ? replacement : l)).join('\n');
      await client.change(uri, next);
    };

    const fieldLine = at(text, 'uint32 timestamp').line;
    await edit(fieldLine, '  ');
    const body = await completionLabels(client, uri, { line: fieldLine, character: 2 });
    for (const label of ['uint8', 'u8', 'vector<T, N>', 'fixed_string<N>', 'SensorReading', 'SensorStatus', 'oneof', 'extensions']) {
      assert.ok(body.includes(label), `message body: '${label}' missing from ${body.join(', ')}`);
    }

    const msgLine = at(text, 'message SensorReading').line;
    await edit(msgLine, 'message SensorReading @1 [');
    assert.deepEqual(await completionLabels(client, uri, { line: msgLine, character: 'message SensorReading @1 ['.length }), ['variable', 'envelope', 'magic', 'legacy_name']);

    const oneofLine = at(text, 'oneof payload').line;
    await edit(oneofLine, '  oneof payload [variable, discriminator = ');
    assert.deepEqual(await completionLabels(client, uri, { line: oneofLine, character: '  oneof payload [variable, discriminator = '.length }),
      ['auto', 'msgid', 'field_order', 'none']);
    await edit(oneofLine, '  oneof payload [variable, ');
    assert.deepEqual(await completionLabels(client, uri, { line: oneofLine, character: '  oneof payload [variable, '.length }),
      ['discriminator', 'max_size', 'min_size']);

    const defaultLine = at(text, 'SensorStatus status').line;
    await edit(defaultLine, '  SensorStatus status = ');
    assert.deepEqual(await completionLabels(client, uri, { line: defaultLine, character: '  SensorStatus status = '.length }), ['OFFLINE', 'ONLINE', 'ERROR']);

    await edit(fieldLine, '  vector<');
    const element = await completionLabels(client, uri, { line: fieldLine, character: '  vector<'.length });
    assert.ok(element.includes('uint8') && element.includes('fixed_string<N>') && !element.includes('string<N>'), element.join(', '));

    const topLine = lines.length - 1;
    await edit(topLine, '');
    const top = await completionLabels(client, uri, { line: topLine, character: 0 });
    assert.deepEqual(top.filter(l => ['message', 'struct', 'enum', 'const', 'service'].includes(l)).sort(), ['const', 'enum', 'message', 'service', 'struct']);
    const items = (await client.request('textDocument/completion', { textDocument: { uri }, position: { line: topLine, character: 0 } })).result as Array<{ label: string; insertText?: string }>;
    assert.match(items.find(i => i.label === 'message')!.insertText!, /@\$\{2:5\}/, 'next free message id');

    // Nothing inside comments.
    assert.deepEqual(await completionLabels(client, uri, at(text, 'Example struct-frame', 3)), []);
  } finally {
    client.close();
  }
});

test('definition, references and document symbols use the syntax tree', async () => {
  const client = await startServer();
  try {
    const file = example('example.sf');
    const text = readFileSync(file, 'utf8');
    const { uri } = await client.open(file);
    const def = await client.request('textDocument/definition', { textDocument: { uri }, position: at(text, 'DeviceStatus device;', 3) });
    assert.deepEqual(def.result, { uri, range: { start: at(text, 'DeviceStatus @3', 0), end: at(text, 'DeviceStatus @3', 'DeviceStatus'.length) } });

    const valueDef = await client.request('textDocument/definition', { textDocument: { uri }, position: at(text, '= ONLINE', 3) });
    assert.deepEqual((valueDef.result as { range: { start: unknown } }).range.start, at(text, 'ONLINE = 1'));

    const refs = await client.request('textDocument/references', {
      textDocument: { uri }, position: at(text, 'SensorReading @1', 1), context: { includeDeclaration: true }
    });
    const refLines = (refs.result as Array<{ uri: string; range: { start: { line: number } } }>).filter(r => r.uri === uri).map(r => r.range.start.line);
    assert.deepEqual(refLines, [at(text, 'SensorReading @1').line, at(text, 'SensorReading reading').line, at(text, 'SensorReading sensor;').line, at(text, 'SensorReading sensor_job').line]);

    const importer = join(scratch(), 'importer.sf');
    writeFileSync(join(importer, '..', 'types.sf'), 'package types;\n\nstruct Point {\n  float x;\n}\n');
    const imp = await client.openText(importer, 'package app;\n\nimport "types.sf";\n\nmessage M @1 {\n  Point p;\n  Pont q;\n}\n');
    assert.deepEqual(imp.diagnostics.map(d => `${d.code} ${d.message.split('\n')[0]}`), ["sf-unknown-type unknown type 'Pont' for field q (did you mean 'Point'?)"]);
    const importDef = await client.request('textDocument/definition', { textDocument: { uri: imp.uri }, position: { line: 2, character: 10 } });
    assert.equal((importDef.result as { uri: string }).uri, pathToFileURL(join(importer, '..', 'types.sf')).href);

    const symbols = await client.request('textDocument/documentSymbol', { textDocument: { uri } });
    const names = (symbols.result as Array<{ name: string; children?: Array<{ name: string }> }>).map(s => `${s.name}(${(s.children ?? []).map(c => c.name).join(',')})`);
    assert.deepEqual(names, [
      'SensorStatus(OFFLINE,ONLINE,ERROR)', 'SensorReading(status,value,name,data,timestamp)', 'Container(reading,payload)',
      'DeviceStatus(device_id,status_code,error_flags,uptime_seconds,cpu_temp)', 'JobMessage(run_immediately,job)'
    ]);
    const folds = await client.request('textDocument/foldingRange', { textDocument: { uri } });
    assert.ok((folds.result as unknown[]).length >= 8);
  } finally {
    client.close();
  }
});

test('rename updates every reference and warns when a struct name feeds magic bytes', async () => {
  const client = await startServer(EXTENSION_ROOT, { capabilities: { workspace: { configuration: false, workspaceEdit: { changeAnnotationSupport: {} } } } });
  try {
    const file = join(scratch(), 'rename.sf');
    const text = 'package r;\n\nenum Mode {\n  A = 0;\n}\n\nstruct Position {\n  float x;\n}\n\nmessage Status @1 {\n  Position pos;\n  Mode mode = Mode.A;\n  array<Position, 2> more;\n}\n\nmessage Pinned @2 [magic = [1, 2]] {\n  Position pos;\n}\n';
    const { uri } = await client.openText(file, text);

    const enumRename = await client.request('textDocument/rename', { textDocument: { uri }, position: at(text, 'Mode {', 1), newName: 'Kind' });
    const enumEdits = (enumRename.result as { changes: Record<string, Array<{ range: { start: { line: number } }; newText: string }>> }).changes[uri];
    assert.deepEqual(enumEdits.map(e => e.range.start.line), [2, 12, 12]);
    assert.ok(!client.received.some(m => m.method?.startsWith('window/showMessage')), 'renaming an enum never changes magic bytes');

    const structRename = await client.request('textDocument/rename', { textDocument: { uri }, position: at(text, 'Position {', 1), newName: 'Location' });
    const result = structRename.result as { documentChanges: Array<{ edits: Array<{ annotationId: string }> }>; changeAnnotations: Record<string, { needsConfirmation: boolean; description: string }> };
    assert.equal(result.documentChanges[0].edits.length, 4);
    assert.ok(result.documentChanges[0].edits.every(e => e.annotationId === 'magic-bytes'));
    assert.equal(result.changeAnnotations['magic-bytes'].needsConfirmation, true);
    const warning = client.received.find(m => m.method?.startsWith('window/showMessage'));
    assert.ok(warning, 'no warning shown');
    assert.match(String(warning.params?.message), /changes the magic bytes of the message that embeds it \(Status\)/);

    // Same character sum: the type code (and so the magic bytes) does not change.
    const count = client.received.length;
    const same = await client.request('textDocument/rename', { textDocument: { uri }, position: at(text, 'Position {', 1), newName: 'Positoin' });
    assert.ok((same.result as { changes?: unknown }).changes, 'plain edit expected');
    assert.equal(client.received.length, count);

    const prepare = await client.request('textDocument/prepareRename', { textDocument: { uri }, position: at(text, 'float x', 1) });
    assert.equal(prepare.result, null, 'primitive types cannot be renamed');
  } finally {
    client.close();
  }
});

function findPython(): string | undefined {
  const candidates = [process.env.STRUCT_FRAME_PYTHON, join(REPO_ROOT, '.venv', 'bin', 'python'), join(REPO_ROOT, '.venv', 'Scripts', 'python.exe')];
  return candidates.find((p): p is string => !!p && existsSync(p));
}

test('offers "Migrate legacy file" and runs struct-frame migrate through the configured command', async t => {
  const python = findPython();
  const client = await startServer(EXTENSION_ROOT, {
    initializationOptions: { compilerCommand: python ? [python, '-m', 'struct_frame'] : ['struct-frame'] },
    env: { PYTHONPATH: join(REPO_ROOT, 'src') }
  });
  try {
    const file = join(scratch(), 'old.sf');
    const text = 'package old;\n\nmessage Ping {\n  option msgid = 7;\n  uint32 seq = 1;\n  repeated uint8 data = 2 [max_size = 4];\n}\n';
    writeFileSync(file, text);
    const { uri, diagnostics } = await client.open(file);
    const actions = await client.request('textDocument/codeAction', {
      textDocument: { uri }, range: diagnostics[0].range, context: { diagnostics }
    });
    const migrate = (actions.result as Array<{ title: string; command?: { command: string; arguments: unknown[] } }>).find(a => a.title.startsWith('Migrate legacy file'));
    assert.ok(migrate?.command, JSON.stringify(actions.result));
    assert.equal(migrate.command.command, 'structFrameLs.migrateFile');

    // A file in the new syntax gets no migrate action.
    const modern = await client.open(example('example.sf'));
    const none = await client.request('textDocument/codeAction', {
      textDocument: { uri: modern.uri }, range: { start: { line: 0, character: 0 }, end: { line: 0, character: 0 } }, context: { diagnostics: [] }
    });
    assert.ok(!(none.result as Array<{ title: string }>).some(a => a.title.startsWith('Migrate')));

    if (!python) {
      t.skip('no struct-frame Python environment (.venv) to run migrate');
      return;
    }
    const run = await client.request('workspace/executeCommand', { command: migrate.command.command, arguments: migrate.command.arguments });
    assert.deepEqual(run.result, { ok: true }, JSON.stringify(client.received.filter(m => m.method?.startsWith('window/showMessage'))));
    const applyEdit = client.received.find(m => m.method === 'workspace/applyEdit');
    const edit = (applyEdit?.params as { edit: { changes: Record<string, Array<{ newText: string }>> } }).edit.changes[uri][0].newText;
    assert.match(edit, /message Ping @7 \{/);
    assert.match(edit, /vector<uint8, 4> data;/);
  } finally {
    client.close();
  }
});
