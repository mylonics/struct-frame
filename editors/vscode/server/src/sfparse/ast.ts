// Syntax tree of the struct-frame schema language: a port of
// src/struct_frame/schema/ast.py. Every node carries its Python class name in `node`
// and uses the Python field names, so the tree serializes to exactly the JSON that
// tests/schema_corpus/generate.py writes.
import { Position } from './diagnostics';
import { Token } from './lexer';

export interface Comments {
  before: Token[];
  after: Token[];
}

export const comments = (): Comments => ({ before: [], after: [] });

export const leadingDocs = (c: Comments): string[] => c.before.filter(t => t.doc).map(t => t.ir_text ?? '');
export const trailingDocs = (c: Comments): string[] => c.after.filter(t => t.doc).map(t => t.ir_text ?? '');

// ── Literals ────────────────────────────────────────────────────────────────

export interface IntLit { node: 'IntLit'; value: bigint; pos: Position; text: string }
export interface FloatLit { node: 'FloatLit'; value: number; pos: Position; text: string }
export interface StrLit { node: 'StrLit'; value: string; pos: Position; text: string }
export interface BoolLit { node: 'BoolLit'; value: boolean; pos: Position }
/** An identifier in value position: a const, an enum member, `inf` or `nan`. */
export interface NameRef { node: 'NameRef'; name: string; pos: Position }
export interface Neg { node: 'Neg'; operand: Literal; pos: Position }
export interface ArrayLit { node: 'ArrayLit'; items: Literal[]; pos: Position }
export interface StructLitField { node: 'StructLitField'; name: string; value: Literal; pos: Position }
export interface StructLit { node: 'StructLit'; fields: StructLitField[]; pos: Position }

export type Literal = IntLit | FloatLit | StrLit | BoolLit | NameRef | Neg | ArrayLit | StructLit;

// ── Types ───────────────────────────────────────────────────────────────────

/**
 * A field type. `container` is the canonical container name (array, vector, string,
 * bytes, fixed_string, fixed_bytes) or null for a plain named type; `spelled` is the
 * word as written (vec, u8, ...).
 */
export interface TypeRef {
  node: 'TypeRef';
  name: string;
  pos: Position;
  spelled: string;
  container: string | null;
  element: TypeRef | null;
  size: Literal | null;
}

export interface Attribute { node: 'Attribute'; name: string; value: Literal | null; pos: Position }

// ── Declarations ────────────────────────────────────────────────────────────

/** Set by the parser on list members: a blank line separates it from the previous one. */
interface Spaced { blank_before?: boolean }

export interface FieldDecl extends Spaced {
  node: 'FieldDecl';
  type: TypeRef;
  name: string;
  pos: Position;
  name_pos: Position;
  attrs: Attribute[];
  default: Literal | null;
  comments: Comments;
}

export interface EnumEntry extends Spaced {
  node: 'EnumEntry';
  name: string;
  value: Literal | null;
  pos: Position;
  comments: Comments;
}

export interface EnumDecl extends Spaced {
  node: 'EnumDecl';
  name: string;
  pos: Position;
  entries: EnumEntry[];
  ext_entries: EnumEntry[] | null;
  attrs: Attribute[];
  comments: Comments;
  dangling: Token[];
  ext_pos: Position | null;
  ext_comments: Comments;
  ext_dangling: Token[];
  ext_blank_before?: boolean;
}

export interface OneofDecl extends Spaced {
  node: 'OneofDecl';
  name: string;
  pos: Position;
  attrs: Attribute[];
  variants: FieldDecl[];
  ext_variants: FieldDecl[] | null;
  comments: Comments;
  dangling: Token[];
  ext_pos: Position | null;
  ext_comments: Comments;
  ext_dangling: Token[];
  ext_blank_before?: boolean;
}

export interface ExtensionsBlock extends Spaced {
  node: 'ExtensionsBlock';
  pos: Position;
  fields: Member[];
  comments: Comments;
  dangling: Token[];
}

export type Member = FieldDecl | OneofDecl | EnumDecl | ExtensionsBlock;

/** `message Name @id [...] { ... }` or, with kind "struct", an id-less struct. */
export interface MessageDecl extends Spaced {
  node: 'MessageDecl';
  kind: 'message' | 'struct';
  name: string;
  pos: Position;
  id: Literal | null;
  attrs: Attribute[];
  members: Member[];
  comments: Comments;
  dangling: Token[];
}

export interface ConstDecl extends Spaced {
  node: 'ConstDecl';
  type: TypeRef;
  name: string;
  value: Literal;
  pos: Position;
  name_pos: Position;
  comments: Comments;
}

export interface RpcDecl extends Spaced {
  node: 'RpcDecl';
  name: string;
  request: TypeRef;
  response: TypeRef | null;
  pos: Position;
  attrs: Attribute[];
  comments: Comments;
}

export interface ServiceDecl extends Spaced {
  node: 'ServiceDecl';
  name: string;
  pos: Position;
  rpcs: RpcDecl[];
  comments: Comments;
  dangling: Token[];
}

export interface ImportDecl extends Spaced {
  node: 'ImportDecl';
  path: string;
  pos: Position;
  comments: Comments;
}

export interface PackageDecl {
  node: 'PackageDecl';
  name: string;
  pos: Position;
  id: Literal | null;
  comments: Comments;
}

export type Decl = MessageDecl | EnumDecl | ConstDecl | ServiceDecl;

export interface File {
  node: 'File';
  path: string | null;
  package: PackageDecl | null;
  imports: ImportDecl[];
  decls: Decl[];
  /** Comments before `package`. */
  header: Token[];
  /** Comments at the end of the file. */
  dangling: Token[];
}

export const fileDocs = (f: File): string[] => f.header.filter(t => t.doc).map(t => t.ir_text ?? '');

/** Top-level and nested declarations of a file, in source order. */
export function* walkDecls(f: File): Generator<{ decl: Decl | EnumDecl; parent: MessageDecl | null }> {
  for (const decl of f.decls) {
    yield { decl, parent: null };
    if (decl.node === 'MessageDecl') {
      for (const m of decl.members) if (m.node === 'EnumDecl') yield { decl: m, parent: decl };
    }
  }
}

/** Every field of a message: plain fields and extension fields (not oneof variants). */
export function messageFields(msg: MessageDecl): FieldDecl[] {
  const out: FieldDecl[] = [];
  for (const m of msg.members) {
    if (m.node === 'FieldDecl') out.push(m);
    else if (m.node === 'ExtensionsBlock') for (const f of m.fields) if (f.node === 'FieldDecl') out.push(f);
  }
  return out;
}

export function messageOneofs(msg: MessageDecl): OneofDecl[] {
  return msg.members.filter((m): m is OneofDecl => m.node === 'OneofDecl');
}

export function oneofVariants(o: OneofDecl): FieldDecl[] {
  return [...o.variants, ...(o.ext_variants ?? [])];
}
