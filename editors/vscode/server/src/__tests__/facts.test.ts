// Every name the compiler defines (from the generated language-facts.json) must have
// documentation in docs.ts and appear in the TextMate grammar. When a new primitive,
// container, attribute or discriminator mode is added to src/struct_frame/language_facts.py,
// these tests point at exactly what the extension is missing.
import assert = require('node:assert/strict');
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test = require('node:test');
import {
  PRIMITIVE_TYPES, PRIMITIVE_ALIASES, CONTAINER_TYPES, KEYWORDS, INT_RANGES, DISCRIMINATOR_MODES, LIMITS, EXACT_LIMITS,
  ATTRIBUTE_KINDS, attributeNames, attributesOf, canonicalPrimitive
} from '../facts';
import { PRIMITIVE_TYPE_DOCS, CONTAINER_DOCS, ATTRIBUTE_DOCS, DISCRIMINATOR_DOCS, KEYWORD_DOCS, primitiveDoc } from '../docs';
import { EXTENSION_ROOT } from './lspClient';

test('every primitive type and short name has documentation', () => {
  for (const type of PRIMITIVE_TYPES) assert.ok(PRIMITIVE_TYPE_DOCS[type], `no PRIMITIVE_TYPE_DOCS entry for '${type}'`);
  assert.deepEqual(Object.keys(PRIMITIVE_TYPE_DOCS).filter(type => !PRIMITIVE_TYPES.includes(type)), [], 'docs for types the compiler does not know');
  for (const alias of Object.keys(PRIMITIVE_ALIASES)) {
    assert.ok(primitiveDoc(alias)?.includes(PRIMITIVE_ALIASES[alias]), `short name '${alias}' has no documentation`);
  }
});

test('every container type has documentation', () => {
  for (const [spelling, info] of Object.entries(CONTAINER_TYPES)) {
    assert.ok(CONTAINER_DOCS[info.canonical], `no CONTAINER_DOCS entry for '${info.canonical}' (spelled '${spelling}')`);
  }
  const canonical = new Set(Object.values(CONTAINER_TYPES).map(info => info.canonical));
  assert.deepEqual(Object.keys(CONTAINER_DOCS).filter(name => !canonical.has(name)), [], 'docs for containers the compiler does not know');
});

test('every attribute of every declaration kind has documentation', () => {
  for (const kind of ATTRIBUTE_KINDS) {
    for (const name of attributeNames(kind)) assert.ok(ATTRIBUTE_DOCS[kind]?.[name], `no ATTRIBUTE_DOCS.${kind} entry for '${name}'`);
    assert.deepEqual([...attributeNames(kind)].sort(), Object.keys(attributesOf(kind)).sort(), `attribute order of ${kind} is incomplete`);
    const stale = Object.keys(ATTRIBUTE_DOCS[kind] ?? {}).filter(name => !attributeNames(kind).includes(name));
    assert.deepEqual(stale, [], `ATTRIBUTE_DOCS.${kind} documents attributes the compiler does not accept`);
  }
  assert.deepEqual(Object.keys(ATTRIBUTE_DOCS).filter(kind => !ATTRIBUTE_KINDS.includes(kind)), []);
});

test('every discriminator mode and keyword has documentation', () => {
  for (const mode of DISCRIMINATOR_MODES) assert.ok(DISCRIMINATOR_DOCS[mode], `no DISCRIMINATOR_DOCS entry for '${mode}'`);
  for (const keyword of KEYWORDS) assert.ok(KEYWORD_DOCS[keyword], `no KEYWORD_DOCS entry for '${keyword}'`);
});

test('facts carry the compiler values exactly', () => {
  assert.ok(PRIMITIVE_TYPES.includes('bytes'));
  assert.equal(INT_RANGES.uint64.max, 18446744073709551615n);
  assert.equal(INT_RANGES.int64.min, -9223372036854775808n);
  assert.deepEqual(LIMITS.msgid, { min: 1, max: 65535 });
  assert.deepEqual(LIMITS.msgidWithPkgid, { min: 1, max: 255 });
  assert.equal(EXACT_LIMITS.sizeOption.max, 65535n);
  assert.equal(canonicalPrimitive('u8'), 'uint8');
  assert.equal(canonicalPrimitive('f64'), 'double');
  assert.equal(CONTAINER_TYPES.vec.canonical, 'vector');
  assert.equal(CONTAINER_TYPES.fstring.canonical, 'fixed_string');
  assert.deepEqual(attributeNames('message'), ['variable', 'envelope', 'magic', 'legacy_name']);
  assert.ok(DISCRIMINATOR_MODES.includes('field_order'));
});

test('the TextMate grammar highlights every type, container, keyword and attribute', () => {
  const grammar = readFileSync(resolve(EXTENSION_ROOT, 'syntaxes', 'sf.tmLanguage.json'), 'utf8');
  const alternations = [...grammar.matchAll(/\\\\b\(([a-z0-9_|]+)\)\\\\b/g)].map(match => match[1].split('|'));
  const highlighted = (name: string): boolean => alternations.some(words => words.includes(name));
  const words = [...PRIMITIVE_TYPES, ...Object.keys(PRIMITIVE_ALIASES), ...Object.keys(CONTAINER_TYPES), ...KEYWORDS, ...DISCRIMINATOR_MODES,
    ...ATTRIBUTE_KINDS.flatMap(kind => attributeNames(kind))];
  for (const word of words) assert.ok(highlighted(word), `grammar does not highlight '${word}'`);
});
