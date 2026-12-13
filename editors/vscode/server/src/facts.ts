// Typed view of the struct-frame language facts.
//
// facts/language-facts.json is generated from src/struct_frame/language_facts.py in the
// struct-frame repo (`python src/struct_frame/language_facts.py --write`) -- the same
// tables the compiler uses -- so primitive types, containers, attributes, accepted values
// and limits here always match the compiler. (The JSON also carries the option tables of
// the old proto-style syntax, which the compiler still reads for `struct-frame migrate`;
// the extension does not use them.) Never hand-edit the JSON; human-readable
// documentation for each name lives in docs.ts.
import * as rawFacts from './facts/language-facts.json';

interface Bounds { min: string; max: string }

interface LanguageFacts {
  schema_version: number;
  primitives: Array<{ name: string; kind: string; size: number | null }>;
  integer_ranges: Record<string, Bounds>;
  float_max: number;
  enum: { size: number; value_range: Bounds };
  primitive_aliases: Record<string, string>;
  container_types: Record<string, { canonical: string; element: string; sizing: string }>;
  keywords: string[];
  attributes: Record<string, Record<string, string>>;
  attribute_order: Record<string, string[]>;
  discriminator: { modes: string[] };
  limits: {
    msgid: Bounds;
    msgid_with_pkgid: Bounds;
    pkgid: Bounds;
    size_option: Bounds;
    one_byte_prefix_max: string;
    extensions_start_min: string;
    magic_bytes_count: string;
    magic_byte: Bounds;
    oneof_size_min: string;
  };
}

const SUPPORTED_SCHEMA_VERSION = 1;

const facts: LanguageFacts = rawFacts;
if (facts.schema_version !== SUPPORTED_SCHEMA_VERSION) {
  throw new Error(`language-facts.json schema_version ${facts.schema_version} is not supported (expected ${SUPPORTED_SCHEMA_VERSION})`);
}

const toRange = (bounds: Bounds): { min: number; max: number } => ({ min: Number(bounds.min), max: Number(bounds.max) });

// ── Types ───────────────────────────────────────────────────────────────────

/** All built-in field types, in compiler order. */
export const PRIMITIVE_TYPES: readonly string[] = facts.primitives.map(p => p.name);
/** Built-in types with a fixed wire size (everything except string and bytes). */
export const FIXED_SIZE_PRIMITIVES: readonly string[] = facts.primitives.filter(p => p.size !== null).map(p => p.name);
const PRIMITIVE_BY_NAME = new Map(facts.primitives.map(p => [p.name, p]));

export function isPrimitive(type: string): boolean {
  return PRIMITIVE_BY_NAME.has(type);
}

export function primitiveSize(type: string): number | null | undefined {
  return PRIMITIVE_BY_NAME.get(type)?.size;
}

/** string and bytes: they need a capacity (string<N>, fixed_bytes<N>, ...). */
export function isStringLike(type: string): boolean {
  const kind = PRIMITIVE_BY_NAME.get(type)?.kind;
  return kind === 'string' || kind === 'bytes';
}

export const INT_RANGES: Readonly<Record<string, { min: bigint; max: bigint }>> = Object.fromEntries(
  Object.entries(facts.integer_ranges).map(([name, bounds]) => [name, { min: BigInt(bounds.min), max: BigInt(bounds.max) }])
);

export const FLOAT_MAX = facts.float_max;
export const ENUM_VALUE_RANGE = toRange(facts.enum.value_range);

// ── Discriminator modes ─────────────────────────────────────────────────────

/** The values of a oneof's `discriminator` attribute. */
export const DISCRIMINATOR_MODES: readonly string[] = facts.discriminator.modes;

// ── Limits ──────────────────────────────────────────────────────────────────

export const LIMITS = {
  msgid: toRange(facts.limits.msgid),
  msgidWithPkgid: toRange(facts.limits.msgid_with_pkgid),
  pkgid: toRange(facts.limits.pkgid),
  sizeOption: toRange(facts.limits.size_option),
  oneBytePrefixMax: Number(facts.limits.one_byte_prefix_max),
  extensionsStartMin: Number(facts.limits.extensions_start_min),
  magicBytesCount: Number(facts.limits.magic_bytes_count),
  magicByte: toRange(facts.limits.magic_byte),
  oneofSizeMin: Number(facts.limits.oneof_size_min)
} as const;

// ── Native schema syntax ────────────────────────────────────────────────────

/** Short spellings of the primitive types (u8 -> uint8, f32 -> float, ...). */
export const PRIMITIVE_ALIASES: Readonly<Record<string, string>> = facts.primitive_aliases;

/** Canonical primitive name for a long or short spelling. */
export function canonicalPrimitive(name: string): string {
  return PRIMITIVE_ALIASES[name] ?? name;
}

/** Every primitive spelling: long names and short aliases. */
export const PRIMITIVE_SPELLINGS: readonly string[] = [...PRIMITIVE_TYPES, ...Object.keys(PRIMITIVE_ALIASES)];

export interface ContainerInfo {
  /** array, vector, string, bytes, fixed_string, fixed_bytes */
  canonical: string;
  /** "elements" (takes an element type), "string" or "bytes" */
  element: string;
  /** "fixed" (exactly N) or "bounded" (up to N, prefixed) */
  sizing: string;
}

/** Sized container types by spelling (array, arr, vector, vec, string, fstring, ...). */
export const CONTAINER_TYPES: Readonly<Record<string, ContainerInfo>> = facts.container_types;

/** Words with a fixed meaning (only the declaration keywords are reserved, and only there). */
export const KEYWORDS: readonly string[] = facts.keywords;

export type AttributeKind = 'message' | 'struct' | 'field' | 'oneof' | 'rpc' | 'enum';

/** Attributes per declaration kind: name -> value type (bool, int, discriminator, magic). */
export function attributesOf(kind: string): Readonly<Record<string, string>> {
  return facts.attributes[kind] ?? {};
}

/** Attribute names of a declaration kind, in the compiler's order. */
export function attributeNames(kind: string): readonly string[] {
  return facts.attribute_order[kind] ?? [];
}

export const ATTRIBUTE_KINDS: readonly string[] = Object.keys(facts.attributes);

/** Exact (bigint) limits, for checks that must match the compiler to the last digit. */
export const EXACT_LIMITS = {
  msgid: { min: BigInt(facts.limits.msgid.min), max: BigInt(facts.limits.msgid.max) },
  msgidWithPkgid: { min: BigInt(facts.limits.msgid_with_pkgid.min), max: BigInt(facts.limits.msgid_with_pkgid.max) },
  pkgid: { min: BigInt(facts.limits.pkgid.min), max: BigInt(facts.limits.pkgid.max) },
  sizeOption: { min: BigInt(facts.limits.size_option.min), max: BigInt(facts.limits.size_option.max) },
  enumValue: { min: BigInt(facts.enum.value_range.min), max: BigInt(facts.enum.value_range.max) },
  magicByte: { min: BigInt(facts.limits.magic_byte.min), max: BigInt(facts.limits.magic_byte.max) },
  magicBytesCount: Number(facts.limits.magic_bytes_count),
  oneofSizeMin: BigInt(facts.limits.oneof_size_min)
} as const;

export function primitiveKind(type: string): string | undefined {
  return PRIMITIVE_BY_NAME.get(type)?.kind;
}
