// Semantic checks of a parsed schema: a port of the checks in
// src/struct_frame/schema/lower.py, which reports them while it builds the compiler's
// model. Codes, messages and positions match Python (see tests/schema_corpus).
//
// Ported (all of lower.py except the parts that need the compiler's model):
//   SF0305 SF0321 SF0322 SF0330-SF0336 SF0340-SF0349 SF0350-SF0352 SF0360 SF0390
//   SF0401-SF0404 SF0407
// Not ported: the package-id consistency check across files (validate_package_id prints
// without a code).
//
// `editorChecks` adds checks the compiler makes later, in the model's validate()
// methods, which print plain messages without an SF code. The editor reports them with
// its own codes (see EDITOR_CODES); they are not part of the shared corpus.
import * as ast from './ast';
import { DiagnosticSink, Position, didYouMean, closestMatch } from './diagnostics';
import { cpLength } from './lexer';
import { floatRepr } from './pyformat';
import {
  ATTRIBUTE_KINDS, DISCRIMINATOR_MODES, EXACT_LIMITS, FLOAT_MAX, INT_RANGES, attributeNames, attributesOf, canonicalPrimitive,
  isPrimitive, primitiveKind
} from '../facts';

// ── The model lowering builds (just what the checks need) ───────────────────

interface ConstValue {
  type: string;
  value: bigint | number | string | boolean;
}

interface PackageModel {
  consts: Map<string, ConstValue>;
  enums: Set<string>;
  /** messages and structs */
  messages: Set<string>;
}

/** Shared state for one check run: every package seen through the file and its imports. */
export class Model {
  readonly packages = new Map<string, PackageModel>();
  readonly processed = new Set<string>();

  pkg(name: string): PackageModel {
    let p = this.packages.get(name);
    if (!p) {
      p = { consts: new Map(), enums: new Set(), messages: new Set() };
      this.packages.set(name, p);
    }
    return p;
  }
}

export interface ResolvedImport {
  /** Unique key of the imported file (its absolute path or URI). */
  key: string;
  file: ast.File;
  /** The imported file has syntax errors. */
  hasErrors: boolean;
}

/** Finds an imported file, as the compiler does (relative to the importing file). */
export type ImportResolver = (importPath: string, fromKey: string | null) => ResolvedImport | null;

export interface CheckOptions {
  /** Key of the file being checked (see ResolvedImport.key). */
  key?: string | null;
  resolve?: ImportResolver;
  /** Hint for SF0360 (the compiler lists the directories it looked in). */
  importHint?: (importPath: string, fromKey: string | null) => string | null;
  model?: Model;
}

type ValueKind = 'int' | 'float' | 'str' | 'bool' | 'name' | 'array' | 'struct';

interface Value {
  kind: ValueKind;
  value: unknown;
  pos: Position;
}

const KIND_WORDS: Record<ValueKind, string> = {
  int: 'an integer', float: 'a number', str: 'a string', bool: 'true or false',
  name: 'a name', array: 'an array', struct: 'a struct value'
};

const LEGACY_ATTRIBUTE_HINTS: Record<string, string> = {
  default: 'write a default after the name: uint32 retry_ms = 1000;',
  size: 'sizes are part of the type: fixed_string<N>, fixed_bytes<N>, array<T, N>',
  max_size: 'sizes are part of the type: string<N>, bytes<N>, vector<T, N>',
  element_size: 'string array elements are typed: vector<fixed_string<N>, COUNT>',
  msgid: 'write the id after the name: message Name @ID { ... }',
  pkgid: 'write the id after the package name: package name @ID;',
  is_envelope: "the attribute is called 'envelope'",
  magic_bytes: "the attribute is called 'magic': [magic = [0xA3, 0x7F]]",
  extensions_start: "put extension fields in an 'extensions { ... }' block at the end"
};

const has = (obj: object, key: string): boolean => Object.prototype.hasOwnProperty.call(obj, key);

class Ctx {
  ok = true;

  constructor(readonly sink: DiagnosticSink, readonly packageName: string, readonly model: Model) {}

  error(code: string, message: string, at: Position | null, length = 1, hint: string | null = null): void {
    this.sink.error(code, message, at, length, hint);
    this.ok = false;
  }

  warning(code: string, message: string, at: Position | null, length = 1, hint: string | null = null): void {
    this.sink.warning(code, message, at, length, hint);
  }

  lookupConst(name: string): ConstValue | undefined {
    const dot = name.indexOf('.');
    if (dot >= 0) {
      const pkg = this.model.packages.get(name.substring(0, dot));
      return pkg?.consts.get(name.substring(dot + 1));
    }
    return this.model.packages.get(this.packageName)?.consts.get(name);
  }

  evaluate(lit: ast.Literal): Value {
    switch (lit.node) {
      case 'IntLit': return { kind: 'int', value: lit.value, pos: lit.pos };
      case 'FloatLit': return { kind: 'float', value: lit.value, pos: lit.pos };
      case 'StrLit': return { kind: 'str', value: lit.value, pos: lit.pos };
      case 'BoolLit': return { kind: 'bool', value: lit.value, pos: lit.pos };
      case 'Neg': {
        const inner = this.evaluate(lit.operand);
        if (inner.kind === 'int') return { kind: 'int', value: -(inner.value as bigint), pos: lit.pos };
        if (inner.kind === 'float') return { kind: 'float', value: -(inner.value as number), pos: lit.pos };
        this.error('SF0401', `'-' needs a number, not ${KIND_WORDS[inner.kind]}`, lit.pos);
        return { kind: 'int', value: 0n, pos: lit.pos };
      }
      case 'NameRef': {
        if (lit.name === 'inf') return { kind: 'float', value: Infinity, pos: lit.pos };
        if (lit.name === 'nan') return { kind: 'float', value: NaN, pos: lit.pos };
        const c = this.lookupConst(lit.name);
        if (c !== undefined) {
          const kind: ValueKind = c.type === 'string' ? 'str' : c.type === 'bool' ? 'bool'
            : c.type === 'float' || c.type === 'double' ? 'float' : 'int';
          return { kind, value: c.value, pos: lit.pos };
        }
        return { kind: 'name', value: lit.name, pos: lit.pos };
      }
      case 'ArrayLit': return { kind: 'array', value: lit.items.map(x => this.evaluate(x)), pos: lit.pos };
      case 'StructLit':
        return {
          kind: 'struct',
          value: lit.fields.map(f => ({ name: f.name, value: this.evaluate(f.value), pos: f.pos })),
          pos: lit.pos
        };
    }
  }

  /** Evaluate *lit* as an integer in [lo, hi]; report and return null otherwise. */
  integer(lit: ast.Literal, what: string, lo: bigint | null, hi: bigint | null): bigint | null {
    return this.integerValue(this.evaluate(lit), what, lo, hi);
  }

  /** Check an already evaluated *val* (evaluating a literal twice reports its errors twice). */
  integerValue(val: Value, what: string, lo: bigint | null, hi: bigint | null): bigint | null {
    if (val.kind === 'name') {
      const name = val.value as string;
      this.error('SF0402', `unknown constant '${name}'`, val.pos, cpLength(name), this.constHint(name));
      return null;
    }
    if (val.kind !== 'int') {
      this.error('SF0401', `${what} must be an integer, not ${KIND_WORDS[val.kind]}`, val.pos);
      return null;
    }
    const v = val.value as bigint;
    if ((lo !== null && v < lo) || (hi !== null && v > hi)) {
      this.error('SF0403', `${what} ${v} is out of range (${lo}..${hi})`, val.pos, v.toString().length);
      return null;
    }
    return v;
  }

  constHint(name: string): string | null {
    const pkg = this.model.packages.get(this.packageName);
    const close = closestMatch(name, pkg ? pkg.consts.keys() : []);
    return close !== undefined ? `did you mean '${close}'?` : null;
  }
}

// ── Types ───────────────────────────────────────────────────────────────────

interface FieldModel {
  isArray: boolean;
  fieldType: string;
  isDefaultType: boolean;
}

function applyType(ctx: Ctx, typ: ast.TypeRef): FieldModel {
  const lo = EXACT_LIMITS.sizeOption.min;
  const hi = EXACT_LIMITS.sizeOption.max;
  const sizeOf = (t: ast.TypeRef, what: string): bigint | null =>
    ctx.integer(t.size ?? { node: 'IntLit', value: 1n, pos: t.pos, text: '' }, what, lo, hi);
  let isArray = false;
  let fieldType: string;
  if (typ.container === 'array' || typ.container === 'vector') {
    isArray = true;
    sizeOf(typ, typ.container === 'array' ? 'array length' : 'vector capacity');
    const elem = typ.element!;
    if (elem.container === 'array' || elem.container === 'vector') {
      ctx.error('SF0321', `nested ${elem.spelled}s are not supported`, elem.pos, cpLength(elem.spelled),
        'wrap the inner array in a struct');
      fieldType = 'uint8';
    } else if (elem.container === 'string' || elem.container === 'bytes') {
      ctx.error('SF0322', `${typ.spelled} elements cannot be bounded ${elem.spelled}s`, elem.pos, cpLength(elem.spelled),
        `use fixed_${elem.container}<N>: each element is stored at full size`);
      fieldType = elem.container;
    } else if (elem.container === 'fixed_string' || elem.container === 'fixed_bytes') {
      fieldType = elem.container === 'fixed_string' ? 'string' : 'bytes';
      sizeOf(elem, 'element capacity');
    } else {
      fieldType = canonicalPrimitive(elem.name);
    }
  } else if (typ.container === 'string' || typ.container === 'bytes') {
    fieldType = typ.container;
    sizeOf(typ, `${typ.spelled} capacity`);
  } else if (typ.container === 'fixed_string' || typ.container === 'fixed_bytes') {
    fieldType = typ.container === 'fixed_string' ? 'string' : 'bytes';
    sizeOf(typ, `${typ.spelled} size`);
  } else {
    fieldType = canonicalPrimitive(typ.name);
  }
  return { isArray, fieldType, isDefaultType: isPrimitive(fieldType) };
}

export function typeText(typ: ast.TypeRef): string {
  if (typ.container === null) return typ.name;
  if (typ.element !== null) return `${typ.container}<${typeText(typ.element)}, N>`;
  return `${typ.container}<N>`;
}

// ── Declarations ────────────────────────────────────────────────────────────

/** Validate attribute names/values for a declaration kind. */
function attrs(ctx: Ctx, list: ast.Attribute[], kind: string, declName: string): Map<string, unknown> {
  const allowed = attributesOf(kind);
  const allowedNames = attributeNames(kind);
  const out = new Map<string, unknown>();
  const seen = new Set<string>(); // every attribute name given so far, valid or not (SF0331)
  for (const attr of list) {
    if (!has(allowed, attr.name)) {
      const legacy = has(LEGACY_ATTRIBUTE_HINTS, attr.name) ? LEGACY_ATTRIBUTE_HINTS[attr.name] : undefined;
      if (allowedNames.length) {
        ctx.error('SF0330', `unknown attribute '${attr.name}' on ${kind} ${declName}` +
          (legacy ? '' : didYouMean(attr.name, allowedNames)), attr.pos, cpLength(attr.name),
          legacy ?? `${kind} attributes: ${allowedNames.join(', ')}`);
      } else {
        ctx.error('SF0330', `${kind}s take no attributes`, attr.pos, cpLength(attr.name));
      }
      continue;
    }
    if (seen.has(attr.name)) {
      ctx.error('SF0331', `attribute '${attr.name}' is given twice`, attr.pos, cpLength(attr.name));
      continue;
    }
    seen.add(attr.name);
    const vtype = allowed[attr.name];
    if (attr.value === null) {
      if (vtype !== 'bool') {
        ctx.error('SF0332', `attribute '${attr.name}' needs a value: [${attr.name} = ...]`, attr.pos, cpLength(attr.name));
        continue;
      }
      out.set(attr.name, true);
      continue;
    }
    if (vtype === 'name') {
      // An identifier, taken as written (never resolved as a constant); a string works too.
      const lit = attr.value;
      const text = lit.node === 'NameRef' ? lit.name : lit.node === 'StrLit' ? lit.value : null;
      if (text === null || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(text)) {
        ctx.error('SF0336', `attribute '${attr.name}' takes a name, e.g. [${attr.name} = OldName]`, lit.pos);
        continue;
      }
      out.set(attr.name, text);
      continue;
    }
    const val = ctx.evaluate(attr.value);
    if (vtype === 'bool') {
      if (val.kind !== 'bool') {
        ctx.error('SF0333', `attribute '${attr.name}' is a flag: write [${attr.name}] or [${attr.name} = true]`, val.pos);
        continue;
      }
      out.set(attr.name, val.value);
    } else if (vtype === 'int') {
      const v = ctx.integerValue(val, `'${attr.name}'`, EXACT_LIMITS.oneofSizeMin, EXACT_LIMITS.sizeOption.max);
      if (v !== null) out.set(attr.name, v);
    } else if (vtype === 'discriminator') {
      const modesHint = `one of: ${DISCRIMINATOR_MODES.join(', ')}`;
      if (val.kind !== 'name' && val.kind !== 'str') {
        ctx.error('SF0334', `discriminator must be a name, not ${KIND_WORDS[val.kind]}`, val.pos, 1, modesHint);
        continue;
      }
      const text = val.value as string;
      if (!DISCRIMINATOR_MODES.includes(text)) {
        ctx.error('SF0334', `invalid discriminator '${text}'${didYouMean(text, DISCRIMINATOR_MODES)}`,
          val.pos, cpLength(text), modesHint);
        continue;
      }
      out.set(attr.name, text);
    } else if (vtype === 'magic') {
      const lo = EXACT_LIMITS.magicByte.min;
      const hi = EXACT_LIMITS.magicByte.max;
      const items = val.value as Value[];
      if (val.kind !== 'array' || items.length !== EXACT_LIMITS.magicBytesCount) {
        ctx.error('SF0335', 'magic needs exactly two bytes, e.g. [magic = [0xA3, 0x7F]]', val.pos);
        continue;
      }
      const got: bigint[] = [];
      let failed = false;
      for (const item of items) {
        if (item.kind !== 'int') {
          ctx.error('SF0335', 'magic bytes must be integers', item.pos);
          failed = true;
          break;
        }
        const v = item.value as bigint;
        if (v === 0n) {
          ctx.error('SF0335', 'magic bytes must be non-zero', item.pos, 1,
            'zero is reserved: it is the seed of messages the receiver does not know');
          failed = true;
          break;
        }
        if (v < lo || v > hi) {
          ctx.error('SF0335', `magic byte ${v} is out of range (${lo}..${hi})`, item.pos);
          failed = true;
          break;
        }
        got.push(v);
      }
      if (!failed) out.set(attr.name, got);
    }
  }
  return out;
}

/** str(val.value) for the values a message quotes. */
/** Check a struct literal for duplicate names (recursively), as _raw_value does. */
function rawValue(ctx: Ctx, val: Value): void {
  if (val.kind === 'array') {
    for (const item of val.value as Value[]) rawValue(ctx, item);
  } else if (val.kind === 'struct') {
    const seen = new Set<string>();
    for (const f of val.value as Array<{ name: string; value: Value; pos: Position }>) {
      if (seen.has(f.name)) {
        ctx.error('SF0407', `'${f.name}' is given twice in a struct value`, f.pos, cpLength(f.name));
        continue;
      }
      seen.add(f.name);
      rawValue(ctx, f.value);
    }
  }
}

const SCALAR_WANT: Record<string, ValueKind[]> = {
  int: ['int'], float: ['int', 'float'], bool: ['bool'], string: ['str'], bytes: ['str', 'array']
};

function defaultValue(ctx: Ctx, f: FieldModel, decl: ast.FieldDecl): void {
  const val = ctx.evaluate(decl.default!);
  if (f.isDefaultType && !f.isArray) {
    const want = SCALAR_WANT[primitiveKind(f.fieldType)!];
    if (val.kind === 'name') {
      const name = val.value as string;
      ctx.error('SF0402', `unknown constant '${name}'`, val.pos, cpLength(name), ctx.constHint(name));
      return;
    }
    if (!want.includes(val.kind)) {
      ctx.error('SF0404', `default of ${decl.name} must be ${KIND_WORDS[want[0]]} ` +
        `(field type ${typeText(decl.type)}), not ${KIND_WORDS[val.kind]}`, val.pos);
      return;
    }
  }
  if (f.isArray && val.kind !== 'array') {
    ctx.error('SF0404', `default of array ${decl.name} must be an array literal such as ` +
      `[1, 2, 3], not ${KIND_WORDS[val.kind]}`, val.pos);
    return;
  }
  rawValue(ctx, val);
}

function field(ctx: Ctx, decl: ast.FieldDecl): void {
  const f = applyType(ctx, decl.type);
  attrs(ctx, decl.attrs, 'field', decl.name);
  if (decl.default !== null) defaultValue(ctx, f, decl);
}

function enumDecl(ctx: Ctx, decl: ast.EnumDecl): void {
  attrs(ctx, decl.attrs, 'enum', decl.name);
  const lo = EXACT_LIMITS.enumValue.min;
  const hi = EXACT_LIMITS.enumValue.max;
  const data = new Set<string>();
  const seen = new Map<bigint, string>();
  const add = (entry: ast.EnumEntry): bigint | null => {
    if (data.has(entry.name)) {
      ctx.error('SF0340', `enum entry '${entry.name}' is declared twice in enum ${decl.name}`, entry.pos, cpLength(entry.name));
      return null;
    }
    let value = entry.value ? ctx.integer(entry.value, `value of ${entry.name}`, lo, hi) : null;
    if (value === null) {
      value = 0n;
      ctx.ok = false;
    } else if (seen.has(value)) {
      ctx.error('SF0341', `${entry.name} = ${value} reuses the value of ${seen.get(value)}`, entry.pos, cpLength(entry.name),
        'enum values must be unique');
    }
    seen.set(value, entry.name);
    data.add(entry.name);
    return value;
  };
  const base = decl.entries.map(add).filter((v): v is bigint => v !== null);
  if (decl.ext_entries !== null) {
    const ext = decl.ext_entries.map(add).filter((v): v is bigint => v !== null);
    if (ext.length) {
      const start = ext.reduce((a, b) => (b < a ? b : a));
      const baseMax = base.length ? base.reduce((a, b) => (b > a ? b : a)) : null;
      if (baseMax !== null && baseMax >= start) {
        ctx.error('SF0342', `extension entries of enum ${decl.name} must have larger values ` +
          `than every base entry (base goes up to ${baseMax})`, decl.ext_pos, 10);
      }
    } else {
      ctx.warning('SF0343', "empty 'extensions' block has no effect", decl.ext_pos, 10);
    }
  }
}

function oneof(ctx: Ctx, decl: ast.OneofDecl): void {
  attrs(ctx, decl.attrs, 'oneof', decl.name);
  const variants = decl.variants;
  const ext = decl.ext_variants ?? [];
  if (decl.ext_variants !== null) {
    if (!ext.length) {
      ctx.warning('SF0343', "empty 'extensions' block has no effect", decl.ext_pos, 10);
    } else if (!variants.length) {
      ctx.error('SF0344', `oneof ${decl.name} needs at least one variant before its 'extensions' block`, decl.ext_pos, 10);
    }
  }
  const names = new Set<string>();
  for (const v of [...variants, ...ext]) {
    if (names.has(v.name)) {
      ctx.error('SF0345', `variant '${v.name}' is declared twice in oneof ${decl.name}`, v.name_pos, cpLength(v.name));
      continue;
    }
    field(ctx, v);
    names.add(v.name);
  }
}

function message(ctx: Ctx, decl: ast.MessageDecl): void {
  if (decl.kind === 'message' && decl.id !== null) {
    const id = ctx.integer(decl.id, `id of message ${decl.name}`, 0n, EXACT_LIMITS.msgid.max);
    if (id !== null && (id & 0xffn) === 0n) {
      // Frames with package 0 / message 0 carry system messages; on profiles with a
      // package byte the low byte of the id is the wire MSG_ID.
      const text = id === 0n
        ? 'message id 0 is reserved for struct-frame system messages'
        : `the low byte of a message id must be non-zero (id ${id} = package byte ${id >> 8n}, message byte 0)`;
      ctx.error('SF0349', text, decl.id.pos, id.toString().length,
        'system messages (heartbeat, ping, RPC) travel as message id 0');
    }
  }
  attrs(ctx, decl.attrs, decl.kind, decl.name);

  const names = new Set<string>();
  const claim = (name: string, at: Position, what: string): boolean => {
    if (names.has(name)) {
      ctx.error('SF0346', `${what} '${name}' is declared twice in ${decl.kind} ${decl.name}`, at, cpLength(name));
      return false;
    }
    names.add(name);
    return true;
  };
  const enums = new Set<string>();
  let number = 0;
  let seenOneof: string | null = null;
  let seenExt: ast.ExtensionsBlock | null = null;
  for (const member of decl.members) {
    if (member.node === 'FieldDecl') {
      if (seenExt !== null) {
        ctx.error('SF0347', "fields cannot follow the 'extensions' block", member.pos, 1,
          'move the field into the block or above it');
      }
      if (seenOneof !== null) {
        ctx.error('SF0348', `field ${member.name} is declared after oneof ${seenOneof}`, member.pos, 1,
          'declare fields before oneofs: oneofs are always encoded after the fields');
      }
      if (!claim(member.name, member.name_pos, 'field')) continue;
      number++;
      field(ctx, member);
    } else if (member.node === 'ExtensionsBlock') {
      if (seenExt !== null) {
        ctx.error('SF0305', "only one 'extensions' block is allowed per scope", member.pos, 10);
        continue;
      }
      seenExt = member;
      if (!member.fields.length) {
        ctx.warning('SF0343', "empty 'extensions' block has no effect", member.pos, 10);
        continue;
      }
      if (number === 0) {
        ctx.error('SF0344', `${decl.kind} ${decl.name} needs at least one field before its 'extensions' block`, member.pos, 10);
      }
      for (const fdecl of member.fields) {
        if (fdecl.node !== 'FieldDecl') continue; // a syntax error (SF0305) already
        if (!claim(fdecl.name, fdecl.name_pos, 'field')) continue;
        number++;
        field(ctx, fdecl);
      }
    } else if (member.node === 'OneofDecl') {
      if (!claim(member.name, member.pos, 'oneof')) continue;
      seenOneof = member.name;
      oneof(ctx, member);
    } else if (member.node === 'EnumDecl') {
      if (enums.has(member.name)) {
        ctx.error('SF0346', `enum '${member.name}' is declared twice in ${decl.kind} ${decl.name}`, member.pos, cpLength(member.name));
        continue;
      }
      enums.add(member.name);
      enumDecl(ctx, member);
    }
  }
}

function constDecl(ctx: Ctx, decl: ast.ConstDecl): ConstValue | null {
  const tname = decl.type.container === null ? canonicalPrimitive(decl.type.name) : null;
  if (tname === null || !isPrimitive(tname) || tname === 'bytes') {
    ctx.error('SF0350', `constant ${decl.name} must have a primitive or string type`, decl.type.pos,
      cpLength(decl.type.spelled || decl.type.name));
    return null;
  }
  const val = ctx.evaluate(decl.value);
  const kind = primitiveKind(tname)!;
  const want = SCALAR_WANT[kind];
  if (!want.includes(val.kind)) {
    if (val.kind === 'name') {
      ctx.error('SF0402', `unknown constant '${val.value}'`, val.pos, cpLength(val.value as string));
    } else {
      ctx.error('SF0404', `constant ${decl.name} of type ${decl.type.spelled} needs ` +
        `${KIND_WORDS[want[want.length - 1]]}, not ${KIND_WORDS[val.kind]}`, val.pos);
    }
    return null;
  }
  let value = val.value as ConstValue['value'];
  if (kind === 'int') {
    const { min, max } = INT_RANGES[tname];
    const v = value as bigint;
    if (v < min || v > max) {
      ctx.error('SF0403', `constant ${decl.name} = ${v} does not fit ${tname} (${min}..${max})`, val.pos);
      return null;
    }
  } else if (kind === 'float') {
    value = Number(value);
    if (tname === 'float' && Number.isFinite(value) && Math.abs(value) > FLOAT_MAX) {
      ctx.error('SF0403', `constant ${decl.name} = ${floatRepr(value)} does not fit float`, val.pos);
      return null;
    }
  }
  return { type: tname, value };
}

// ── Files ───────────────────────────────────────────────────────────────────

/**
 * Run the semantic checks of lower.py over *tree*. Like the compiler, imported files are
 * read first (their declarations are visible to this file); their own diagnostics are
 * not reported here. Returns false when lowering would fail.
 */
export function checkFile(tree: ast.File, sink: DiagnosticSink, options: CheckOptions = {}): boolean {
  const model = options.model ?? new Model();
  const key = options.key ?? null;
  if (key !== null) model.processed.add(key);
  if (tree.package === null) return false;
  const packageName = tree.package.name;
  const pkg = model.pkg(packageName);
  const ctx = new Ctx(sink, packageName, model);

  if (tree.package.id !== null) {
    const id = ctx.integer(tree.package.id, `id of package ${packageName}`, EXACT_LIMITS.pkgid.min, EXACT_LIMITS.pkgid.max);
    if (id === null) return false;
  }

  for (const imp of tree.imports) {
    const resolved = options.resolve ? options.resolve(imp.path, key) : null;
    if (resolved === null) {
      if (!options.resolve) continue; // no file system: imports are not checked
      ctx.error('SF0360', `cannot find imported file '${imp.path}'`, imp.pos, 6, options.importHint?.(imp.path, key) ?? null);
      return false;
    }
    if (model.processed.has(resolved.key)) continue;
    if (resolved.hasErrors) return false;
    const ok = checkFile(resolved.file, new DiagnosticSink(), { ...options, key: resolved.key, model });
    if (!ok) return false;
  }

  // Constants first, so sizes and defaults can refer to constants declared later on.
  for (const decl of tree.decls) {
    if (decl.node !== 'ConstDecl') continue;
    if (pkg.consts.has(decl.name)) {
      ctx.error('SF0351', `constant '${decl.name}' is declared twice in package ${packageName}`, decl.name_pos, cpLength(decl.name));
      continue;
    }
    const c = constDecl(ctx, decl);
    if (c !== null) pkg.consts.set(decl.name, c);
  }

  for (const decl of tree.decls) {
    if (decl.node === 'EnumDecl') {
      if (pkg.enums.has(decl.name)) {
        ctx.error('SF0352', `enum '${decl.name}' is declared twice in package ${packageName}`, decl.pos, 4);
        continue;
      }
      pkg.enums.add(decl.name);
      enumDecl(ctx, decl);
    } else if (decl.node === 'MessageDecl') {
      if (pkg.messages.has(decl.name)) {
        ctx.error('SF0352', `${decl.kind} '${decl.name}' is declared twice in package ${packageName}`, decl.pos, decl.kind.length);
        continue;
      }
      pkg.messages.add(decl.name);
      message(ctx, decl);
    } else if (decl.node === 'ServiceDecl') {
      ctx.error('SF0390', 'service declarations are not supported yet', decl.pos, 7);
    }
  }
  return ctx.ok;
}

// ── Editor-only checks ──────────────────────────────────────────────────────

/**
 * Codes of the checks the compiler makes in its model's validate() step (which prints
 * them without an SF code). The editor reports them under these codes.
 */
export const EDITOR_CODES = {
  unknownType: 'sf-unknown-type',
  duplicateId: 'sf-duplicate-id',
  idRange: 'sf-id-range',
  nameCollision: 'sf-name-collision'
} as const;

export interface TypeIndex {
  /** Types of a package by name: kind is 'message', 'struct' or 'enum'. */
  types(pkg: string): Map<string, string> | undefined;
  /** Names of packages visible to the file (its own and the ones it imports). */
  visiblePackages: string[];
}

/** Type names declared in a file: name -> kind. */
export function declaredTypes(tree: ast.File): Map<string, string> {
  const out = new Map<string, string>();
  for (const d of tree.decls) {
    if (d.node === 'MessageDecl') out.set(d.name, d.kind);
    else if (d.node === 'EnumDecl') out.set(d.name, 'enum');
  }
  return out;
}

/**
 * Checks of the compiler's validate() step that are local to a file: unknown field
 * types, duplicate message ids, message ids out of range for a package with an id, and
 * enum/message name collisions.
 */
export function editorChecks(tree: ast.File, sink: DiagnosticSink, index: TypeIndex): void {
  if (tree.package === null) return;
  const own = tree.package.name;
  const pkgid = tree.package.id?.node === 'IntLit' ? tree.package.id.value : null;

  const resolves = (name: string, msg: ast.MessageDecl): boolean => {
    if (isPrimitive(canonicalPrimitive(name))) return true;
    if (!name.includes('.')) {
      if (msg.members.some(m => m.node === 'EnumDecl' && m.name === name)) return true;
      return index.visiblePackages.some(p => index.types(p)?.has(name));
    }
    const dot = name.indexOf('.');
    const types = index.types(name.substring(0, dot));
    return !!types?.has(name.substring(dot + 1));
  };
  const allNames = (msg: ast.MessageDecl): string[] => {
    const names = new Set<string>();
    for (const p of index.visiblePackages) for (const n of index.types(p)?.keys() ?? []) names.add(n);
    for (const m of msg.members) if (m.node === 'EnumDecl') names.add(m.name);
    return [...names];
  };
  const checkType = (typ: ast.TypeRef, fieldName: string, msg: ast.MessageDecl): void => {
    const t = typ.element ?? typ;
    if (t.container !== null) return;
    if (resolves(t.name, msg)) return;
    sink.error(EDITOR_CODES.unknownType, `unknown type '${t.name}' for field ${fieldName}${didYouMean(t.name, allNames(msg))}`,
      t.pos, cpLength(t.name), 'declare it, or import the file that declares it');
  };

  const ids = new Map<bigint, string>();
  const kinds = new Map<string, string>();
  for (const decl of tree.decls) {
    if (decl.node === 'EnumDecl' || decl.node === 'MessageDecl') {
      const prev = kinds.get(decl.name);
      const kind = decl.node === 'EnumDecl' ? 'enum' : decl.kind;
      if (prev !== undefined && (prev === 'enum') !== (kind === 'enum')) {
        sink.error(EDITOR_CODES.nameCollision, `name collision: enum and ${prev === 'enum' ? kind : prev} '${decl.name}' in package ${own}`,
          decl.pos, decl.node === 'EnumDecl' ? 4 : decl.kind.length);
      }
      if (prev === undefined) kinds.set(decl.name, kind);
    }
    if (decl.node !== 'MessageDecl') continue;
    if (decl.kind === 'message' && decl.id?.node === 'IntLit') {
      const id = decl.id.value;
      const other = ids.get(id);
      if (other !== undefined) {
        sink.error(EDITOR_CODES.duplicateId, `duplicate message id ${id} in package '${own}': already used by ${other}`,
          decl.id.pos, cpLength(decl.id.text));
      } else {
        ids.set(id, decl.name);
      }
      const { min, max } = EXACT_LIMITS.msgidWithPkgid;
      if (pkgid !== null && (id < min || id > max) && (id & 0xffn) !== 0n) {
        sink.error(EDITOR_CODES.idRange, `message id ${id} is out of range (${min}..${max}): package ${own} has an id ` +
          `(@${pkgid}), so the wire id is (package id << 8) | message id`, decl.id.pos, cpLength(decl.id.text));
      }
    }
    for (const m of decl.members) {
      if (m.node === 'FieldDecl') checkType(m.type, m.name, decl);
      else if (m.node === 'ExtensionsBlock') for (const f of m.fields) { if (f.node === 'FieldDecl') checkType(f.type, f.name, decl); }
      else if (m.node === 'OneofDecl') for (const v of ast.oneofVariants(m)) checkType(v.type, v.name, decl);
    }
  }
}

export { ATTRIBUTE_KINDS };
