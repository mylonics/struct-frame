// Parity with the Python front end: the TypeScript parser and checks must produce exactly
// the syntax tree and diagnostics (code, severity, message, position, length, hint) that
// tests/schema_corpus/generate.py recorded from src/struct_frame/schema for every schema in
// tests/schema_corpus/{valid,invalid}.
import assert = require('node:assert/strict');
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import test = require('node:test');
import { DiagnosticSink, astToJson, checkFile, diagnosticToJson, parseText, ResolvedImport } from '../sfparse';
import { REPO_ROOT } from './lspClient';

const CORPUS = join(REPO_ROOT, 'tests', 'schema_corpus');

function schemaFiles(dir: string): string[] {
  if (!existsSync(dir)) return [];
  const out: string[] = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...schemaFiles(full));
    else if (entry.isFile() && entry.name.endsWith('.sf')) out.push(full);
  }
  return out.sort();
}

// Python reads the files with universal newlines (a Windows checkout may have CRLF).
const readText = (path: string): string => readFileSync(path, 'utf8').replace(/\r\n/g, '\n');

function resolveImport(importPath: string, fromKey: string | null): ResolvedImport | null {
  const candidate = join(fromKey ? dirname(fromKey) : CORPUS, importPath);
  if (!existsSync(candidate)) return null;
  const { file, sink } = parseText(readText(candidate));
  return { key: candidate, file, hasErrors: sink.errors.length > 0 };
}

/** What the TypeScript side produces, in the corpus JSON format. */
function analyse(path: string): { ast: unknown; diagnostics: unknown[] } {
  const { file, sink } = parseText(readText(path));
  const diagnostics = sink.diagnostics.map(d => diagnosticToJson(d, 'parse'));
  if (!sink.errors.length && file.package !== null) {
    const lowered = new DiagnosticSink();
    checkFile(file, lowered, { key: path, resolve: resolveImport });
    diagnostics.push(...lowered.diagnostics.map(d => diagnosticToJson(d, 'lower')));
  }
  return { ast: astToJson(file), diagnostics };
}

const files = [...schemaFiles(join(CORPUS, 'valid')), ...schemaFiles(join(CORPUS, 'invalid'))];

test('the shared schema corpus is populated', () => {
  assert.ok(files.filter(f => f.includes(`${join('valid', 'repo')}`)).length >= 30, 'repository schemas missing from tests/schema_corpus/valid/repo');
  assert.ok(schemaFiles(join(CORPUS, 'invalid')).length >= 40, 'invalid cases missing from tests/schema_corpus/invalid');
});

for (const file of files) {
  const name = relative(CORPUS, file).split('\\').join('/');
  test(`corpus: ${name}`, () => {
    const stem = file.slice(0, -'.sf'.length);
    const expectedAst = JSON.parse(readFileSync(`${stem}.ast.json`, 'utf8'));
    const expectedDiags = JSON.parse(readFileSync(`${stem}.diag.json`, 'utf8'));
    const actual = analyse(file);
    assert.deepStrictEqual(actual.diagnostics, expectedDiags, `${name}: diagnostics differ from Python`);
    assert.deepStrictEqual(actual.ast, expectedAst, `${name}: syntax tree differs from Python`);
  });
}
