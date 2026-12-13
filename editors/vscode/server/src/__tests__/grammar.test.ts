// Token snapshot tests for syntaxes/sf.tmLanguage.json, tokenized with the same engine
// VS Code uses (vscode-textmate + the Oniguruma regex library).
//
// Update the snapshot after an intended grammar change with:
//   UPDATE_SNAPSHOTS=1 npm test
import assert = require('node:assert/strict');
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import test = require('node:test');
import { EXTENSION_ROOT } from './lspClient';

// eslint-disable-next-line @typescript-eslint/no-var-requires
const textmate = require('vscode-textmate') as typeof import('vscode-textmate');
// Typed by hand: the package's .d.ts needs the DOM's WebAssembly types.
// eslint-disable-next-line @typescript-eslint/no-var-requires
const oniguruma = require('vscode-oniguruma') as {
  loadWASM(data: ArrayBuffer): Promise<void>;
  OnigScanner: new (patterns: string[]) => import('vscode-textmate').OnigScanner;
  OnigString: new (s: string) => import('vscode-textmate').OnigString;
};

const GRAMMAR = resolve(EXTENSION_ROOT, 'syntaxes', 'sf.tmLanguage.json');
const FIXTURES = resolve(EXTENSION_ROOT, 'server', 'src', '__tests__', 'fixtures');

type Grammar = import('vscode-textmate').IGrammar;

let grammarPromise: Promise<Grammar> | undefined;

function loadGrammar(): Promise<Grammar> {
  grammarPromise ??= (async () => {
    const wasm = readFileSync(join(require.resolve('vscode-oniguruma'), '..', 'onig.wasm'));
    await oniguruma.loadWASM(wasm.buffer.slice(wasm.byteOffset, wasm.byteOffset + wasm.byteLength) as ArrayBuffer);
    const registry = new textmate.Registry({
      onigLib: Promise.resolve({
        createOnigScanner: (patterns: string[]) => new oniguruma.OnigScanner(patterns),
        createOnigString: (s: string) => new oniguruma.OnigString(s)
      }),
      loadGrammar: async (scopeName: string) => {
        if (scopeName !== 'source.sf') return null;
        return textmate.parseRawGrammar(readFileSync(GRAMMAR, 'utf8'), GRAMMAR);
      }
    });
    const grammar = await registry.loadGrammar('source.sf');
    assert.ok(grammar, 'grammar did not load');
    return grammar;
  })();
  return grammarPromise;
}

/** Each line as [token text, innermost scopes] pairs (whitespace-only tokens dropped). */
async function tokenize(text: string): Promise<Array<Array<[string, string]>>> {
  const grammar = await loadGrammar();
  let state = textmate.INITIAL;
  const out: Array<Array<[string, string]>> = [];
  for (const line of text.split('\n')) {
    const result = grammar.tokenizeLine(line, state);
    const tokens: Array<[string, string]> = [];
    for (const t of result.tokens) {
      const piece = line.substring(t.startIndex, t.endIndex);
      if (!piece.trim()) continue;
      tokens.push([piece, t.scopes.slice(1).join(' ')]);
    }
    out.push(tokens);
    state = result.ruleStack;
  }
  return out;
}

/** The innermost scope of the first token with exactly this text on a line. */
function scopeOf(lines: Array<Array<[string, string]>>, lineNo: number, text: string): string {
  const hit = lines[lineNo - 1].find(([t]) => t === text);
  assert.ok(hit, `line ${lineNo}: no token '${text}' in ${JSON.stringify(lines[lineNo - 1])}`);
  const scopes = hit[1].split(' ');
  return scopes[scopes.length - 1];
}

test('grammar: token snapshot of the highlight fixture', async () => {
  const fixture = join(FIXTURES, 'highlight.sf');
  const snapshotPath = join(FIXTURES, 'highlight.tokens.json');
  const lines = await tokenize(readFileSync(fixture, 'utf8').replace(/\r\n/g, '\n'));
  const actual = JSON.stringify(lines.map((tokens, i) => ({ line: i + 1, tokens })), null, 1) + '\n';
  if (process.env.UPDATE_SNAPSHOTS || !existsSync(snapshotPath)) writeFileSync(snapshotPath, actual);
  assert.equal(actual, readFileSync(snapshotPath, 'utf8').replace(/\r\n/g, '\n'), 'token snapshot changed (UPDATE_SNAPSHOTS=1 npm test to accept)');
});

test('grammar: key constructs get the expected scopes', async () => {
  const lines = await tokenize(readFileSync(join(FIXTURES, 'highlight.sf'), 'utf8').replace(/\r\n/g, '\n'));
  const expect = (line: number, text: string, scope: string): void => assert.equal(scopeOf(lines, line, text), scope, `line ${line} '${text}'`);
  expect(1, '///', 'punctuation.definition.comment.sf');
  expect(3, 'package', 'keyword.other.package.sf');
  expect(3, 'robot', 'entity.name.namespace.sf');
  expect(3, '1', 'constant.numeric.id.sf');
  expect(5, 'import', 'keyword.control.import.sf');
  expect(7, 'const', 'storage.type.const.sf');
  expect(7, 'uint8', 'support.type.primitive.sf');
  expect(7, 'NAME_LEN', 'variable.other.constant.sf');
  expect(8, '\\n', 'constant.character.escape.sf');
  expect(8, '\\q', 'invalid.illegal.escape.sf');
  expect(10, 'enum', 'storage.type.enum.sf');
  expect(10, 'Mode', 'entity.name.type.enum.sf');
  expect(11, 'IDLE', 'variable.other.enummember.sf');
  expect(12, '0x01', 'constant.numeric.hex.sf');
  expect(13, 'extensions', 'keyword.other.extensions.sf');
  expect(14, 'TURBO', 'variable.other.enummember.sf');
  expect(19, 'struct', 'storage.type.struct.sf');
  expect(19, 'Position', 'entity.name.type.struct.sf');
  expect(20, 'lat', 'variable.other.member.sf');
  expect(20, '1.5e3', 'constant.numeric.decimal.sf');
  expect(21, 'f64', 'support.type.primitive.sf');
  expect(21, 'inf', 'constant.language.float.sf');
  expect(22, 'common.Point', 'entity.name.type.sf');
  expect(22, 'x', 'variable.other.property.sf');
  expect(25, 'message', 'storage.type.message.sf');
  expect(25, 'Status', 'entity.name.type.message.sf');
  expect(25, '0x1F', 'constant.numeric.id.sf');
  expect(25, 'variable', 'entity.other.attribute-name.sf');
  expect(25, 'magic', 'entity.other.attribute-name.sf');
  expect(26, 'u32', 'support.type.primitive.sf');
  expect(26, 'uptime_ms', 'variable.other.member.sf');
  expect(27, 'fixed_string', 'support.type.container.sf');
  expect(27, 'NAME_LEN', 'variable.other.constant.size.sf');
  expect(7, '=', 'keyword.operator.assignment.sf');
  expect(28, 'vector', 'support.type.container.sf');
  expect(28, 'fstring', 'support.type.container.sf');
  expect(29, 'Mode', 'entity.name.type.sf');
  expect(29, 'IDLE', 'variable.other.constant.sf');
  expect(30, 'Position', 'entity.name.type.sf');
  expect(31, 'true', 'constant.language.boolean.sf');
  expect(35, 'oneof', 'storage.type.oneof.sf');
  expect(35, 'body', 'variable.other.oneof.sf');
  expect(35, 'field_order', 'support.constant.discriminator.sf');
  expect(35, 'max_size', 'entity.other.attribute-name.sf');
  expect(43, 'service', 'storage.type.service.sf');
  expect(44, 'rpc', 'storage.type.rpc.sf');
  expect(44, 'get', 'entity.name.function.rpc.sf');
  expect(44, '->', 'keyword.operator.arrow.sf');
  expect(44, 'idempotent', 'entity.other.attribute-name.sf');
  expect(48, 'option', 'invalid.deprecated.legacy.sf');
  expect(49, 'repeated', 'invalid.deprecated.legacy.sf');
});

test('grammar: every repository schema tokenizes and ends at the top level', async () => {
  const grammar = await loadGrammar();
  const { REPO_ROOT } = await import('./lspClient');
  const corpus = join(REPO_ROOT, 'tests', 'schema_corpus', 'valid', 'repo');
  const files: string[] = [];
  const walk = (dir: string): void => {
    for (const e of require('node:fs').readdirSync(dir, { withFileTypes: true })) {
      const full = join(dir, e.name);
      if (e.isDirectory()) walk(full);
      else if (e.name.endsWith('.sf')) files.push(full);
    }
  };
  walk(corpus);
  assert.ok(files.length > 20);
  for (const file of files) {
    let state = textmate.INITIAL;
    for (const line of readFileSync(file, 'utf8').replace(/\r\n/g, '\n').split('\n')) state = grammar.tokenizeLine(line, state).ruleStack;
    // Back at the top level: every block the grammar opened was closed.
    assert.ok(state.equals(textmate.INITIAL) || (state as unknown as { depth: number }).depth === 1, `${file}: grammar did not return to the top level`);
  }
});
