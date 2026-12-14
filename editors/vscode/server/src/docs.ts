// Human-written documentation for every name in facts/language-facts.json.
//
// The names themselves come from the compiler (see facts.ts); this file only adds the
// prose. __tests__/facts.test.ts fails when the compiler gains a primitive, container,
// attribute or discriminator mode that has no entry here, so new language features
// always get hover text. Numbers that the compiler defines are interpolated from
// LIMITS, never retyped.
import { INT_RANGES, LIMITS, ENUM_VALUE_RANGE, PRIMITIVE_ALIASES, attributeNames } from './facts';

const range = (r: { min: number; max: number }): string => `${r.min}–${r.max}`;
const intRange = (type: string): string => `${INT_RANGES[type].min} to ${INT_RANGES[type].max}`;
const SIZE = range(LIMITS.sizeOption);
const PREFIX_MAX = LIMITS.oneBytePrefixMax;

export const PRIMITIVE_TYPE_DOCS: Readonly<Record<string, string>> = {
  int8: `Signed 8-bit integer (${intRange('int8')})`,
  int16: `Signed 16-bit integer (${intRange('int16')})`,
  int32: `Signed 32-bit integer (${intRange('int32')})`,
  int64: `Signed 64-bit integer (${intRange('int64')})`,
  uint8: `Unsigned 8-bit integer (${intRange('uint8')})`,
  uint16: `Unsigned 16-bit integer (${intRange('uint16')})`,
  uint32: `Unsigned 32-bit integer (${intRange('uint32')})`,
  uint64: `Unsigned 64-bit integer (${intRange('uint64')})`,
  float: 'Single-precision floating point (32-bit IEEE 754)',
  double: 'Double-precision floating point (64-bit IEEE 754)',
  bool: 'Boolean value (1 byte: `true` or `false`)',
  string: 'UTF-8 text. As a field type it needs a capacity: `string<N>` (length prefix + up to N bytes) or `fixed_string<N>` (exactly N bytes). A `const string` has none.',
  bytes: 'Raw bytes. As a field type it needs a capacity: `bytes<N>` (length prefix + up to N bytes) or `fixed_bytes<N>` (exactly N bytes).'
};

/** Hover text for a primitive spelling (long name or short alias). */
export function primitiveDoc(spelling: string): string | undefined {
  const canonical = PRIMITIVE_ALIASES[spelling];
  if (canonical) return `${PRIMITIVE_TYPE_DOCS[canonical]}. Short name of \`${canonical}\` (the same type).`;
  const doc = PRIMITIVE_TYPE_DOCS[spelling];
  if (doc === undefined) return undefined;
  const alias = Object.entries(PRIMITIVE_ALIASES).find(([, long]) => long === spelling)?.[0];
  return alias ? `${doc}. Short name: \`${alias}\`.` : doc;
}

const PREFIX_TEXT = `The prefix is 1 byte when N ≤ ${PREFIX_MAX} and 2 bytes (\`uint16\`) above. N is ${SIZE}, an integer or a constant.`;

/** Container types by canonical name. */
export const CONTAINER_DOCS: Readonly<Record<string, string>> = {
  array: `\`array<T, N>\` — exactly N elements of T, always all on the wire. Elements can be primitives, enums, structs, messages, \`fixed_string<N>\` or \`fixed_bytes<N>\`. N is ${SIZE}.`,
  vector: `\`vector<T, N>\` — a count prefix and up to N elements of T. ${PREFIX_TEXT}`,
  string: `\`string<N>\` — a length prefix and up to N bytes of UTF-8 text. ${PREFIX_TEXT}`,
  bytes: `\`bytes<N>\` — a length prefix and up to N raw bytes. ${PREFIX_TEXT}`,
  fixed_string: `\`fixed_string<N>\` — exactly N bytes of UTF-8 text, zero-padded. N is ${SIZE}.`,
  fixed_bytes: `\`fixed_bytes<N>\` — exactly N raw bytes, zero-padded. N is ${SIZE}.`
};

const LEGACY_NAME_TEXT = 'The name this type had before it was renamed: `[legacy_name = OldName]`. Messages that embed the type compute their magic bytes (and the package `WIRE_HASH`) from this name, so the rename does not change the wire, and `struct-frame diff` reports it as a rename. Field renames never change the magic bytes and need nothing.';

const DISCRIMINATOR_TEXT = 'How the active variant is identified on the wire: `auto` (default), `msgid`, `field_order` or `none`.';

/** Attribute documentation (markdown), by declaration kind and attribute name. */
export const ATTRIBUTE_DOCS: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  message: {
    variable: 'Variable-length encoding: vectors, strings and bytes only send the bytes in use, and discriminated oneofs are trimmed to the active variant.',
    envelope: 'Envelope message: it holds exactly one `oneof` whose variants are all messages, and gets `wrap`/`unwrap` helpers.',
    magic: `Fixed magic bytes (the CRC seed) instead of the computed ones: \`[magic = [0xA3, 0x7F]]\`, exactly ${LIMITS.magicBytesCount} bytes, each ${range(LIMITS.magicByte)}. Use it when a change would alter the computed magic bytes but the wire layout is genuinely unchanged.`,
    legacy_name: LEGACY_NAME_TEXT
  },
  struct: {
    variable: 'Variable-length encoding for this struct: vectors, strings and bytes only send the bytes in use.',
    legacy_name: LEGACY_NAME_TEXT
  },
  field: {
    flatten: 'Only on struct-typed fields: the struct\'s fields appear directly in the parent in `to_dict()` and GraphQL. Names must not collide.'
  },
  oneof: {
    discriminator: DISCRIMINATOR_TEXT,
    variable: 'Adds a `uint16` length prefix before the variant bytes, so receivers can skip variants they do not know (forward compatible). The parent message must be `[variable]`.',
    max_size: `Reserve a union buffer of at least N bytes (${SIZE}) for a trimmed oneof, so variants can be added later without changing the size. Not valid with \`[variable]\`.`,
    min_size: `Guarantee a minimum wire payload of N bytes (${SIZE}) for a variable oneof, or for a trimmed oneof that is the only variable-length field.`
  },
  rpc: {
    idempotent: 'The call may be executed more than once (a retry after a lost response is safe).'
  }
};

export function attributeDoc(kind: string, name: string): string | undefined {
  return ATTRIBUTE_DOCS[kind]?.[name];
}

/** Hover markdown for an attribute, with a heading. */
export function attributeHover(kind: string, name: string): string | undefined {
  const doc = attributeDoc(kind, name);
  if (doc === undefined) return undefined;
  return `**${name}** *(${kind} attribute)*\n\n${doc}`;
}

export const DISCRIMINATOR_DOCS: Readonly<Record<string, string>> = {
  auto: 'Default. Uses `msgid` (uint16, 2 bytes) if every variant is a message with an id; otherwise `field_order` (uint8, 1 byte).',
  msgid: 'uint16 discriminator holding the active variant\'s message id. Every variant must be a message with an id.',
  field_order: 'uint8 discriminator holding the 1-based position of the active variant. A typed companion enum is generated. Reordering variants changes the wire format.',
  none: 'No discriminator stored (0 bytes). The application tracks the active variant itself.'
};

const attrList = (kind: string): string => attributeNames(kind).map(name => `\`${name}\``).join(', ');

export const KEYWORD_DOCS: Readonly<Record<string, string>> = {
  package: `**package** *(keyword)*\n\nThe first declaration of every file: the namespace (or name prefix) of the generated code. An optional package id (${range(LIMITS.pkgid)}) follows \`@\`; with one, message ids are ${range(LIMITS.msgidWithPkgid)} and the wire id is \`(package id << 8) | message id\`.\n\n\`\`\`sf\npackage sensors @5;\n\`\`\``,
  import: '**import** *(keyword)*\n\nMakes the declarations of another `.sf` file visible. Imports come right after `package`. Types of another package are written qualified when ambiguous (`common.Position`), constants always (`common.NAME_LEN`).\n\n```sf\nimport "types.sf";\n```',
  message: `**message** *(keyword)*\n\nA type that is sent in a frame on its own. Its id follows \`@\`: ${range(LIMITS.msgid)} without a package id, ${range(LIMITS.msgidWithPkgid)} with one; the low byte must be non-zero (id 0 is reserved for system messages). Fields are encoded in declaration order. Attributes: ${attrList('message')}.\n\n\`\`\`sf\nmessage Heartbeat @1 {\n  uint64 timestamp;\n}\n\`\`\``,
  struct: `**struct** *(keyword)*\n\nA type that is only embedded in other messages: it has no id. Attributes: ${attrList('struct')}.\n\n\`\`\`sf\nstruct Position {\n  double lat;\n  double lon;\n}\n\`\`\``,
  enum: `**enum** *(keyword)*\n\nAn enumeration stored in one byte. Every entry has an explicit, unique value (${range(ENUM_VALUE_RANGE)}). Declared at package level or inside a message.\n\n\`\`\`sf\nenum Mode {\n  IDLE = 0;\n  RUNNING = 1;\n}\n\`\`\``,
  const: '**const** *(keyword)*\n\nA typed, named value (a primitive or `string`). Usable as a size and as a default, and emitted into the generated code.\n\n```sf\nconst uint8 NAME_LEN = 16;\n```',
  oneof: `**oneof** *(keyword)*\n\nA union: exactly one variant is active. Declared after the message's fields. Attributes: ${attrList('oneof')}.`,
  extensions: '**extensions** *(keyword)*\n\nThe block of fields (or oneof variants, or enum entries) added in a later revision. Older receivers zero-fill missing extension fields, and extensions never change the magic bytes. One block per scope, at the end.',
  service: '**service** *(keyword)*\n\nRequest/response calls between nodes. Parsed and checked; code generation is not available yet, so the compiler rejects a schema that declares one.',
  rpc: `**rpc** *(keyword)*\n\nOne call of a service: \`rpc name(Request) -> Response;\`. Without \`->\` the call is acknowledged with a status only. Attributes: ${attrList('rpc')}.`,
  true: '**true** *(literal)*',
  false: '**false** *(literal)*',
  inf: '**inf** *(float literal)*\n\nPositive infinity, as a default of a `float` or `double` field (`-inf` for negative infinity).',
  nan: '**nan** *(float literal)*\n\nNot-a-number, as a default of a `float` or `double` field.'
};
