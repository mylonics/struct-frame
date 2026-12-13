// Document analysis for the language server, built on the TypeScript port of the
// struct-frame front end (sfparse/). Everything here works in the front end's
// coordinates (1-based lines, 1-based code-point columns); server.ts converts to LSP
// positions (0-based, UTF-16) at the edges.
import {
  ast, COMMENT, EOF, IDENT, INT, PUNCT, STRING, Token, Diagnostic, DiagnosticSink, cpLength, parseText,
  checkFile, editorChecks, ResolvedImport, TypeIndex
} from './sfparse';

export interface Span {
  line: number;
  col: number;
  length: number;
}

export type DeclKind = 'message' | 'struct' | 'enum' | 'const' | 'service';

/** A named declaration that other declarations can refer to. */
export interface DeclInfo {
  uri: string;
  pkg: string;
  name: string;
  kind: DeclKind;
  node: ast.MessageDecl | ast.EnumDecl | ast.ConstDecl | ast.ServiceDecl;
  /** The enclosing message of a nested enum. */
  parent: ast.MessageDecl | null;
  nameSpan: Span;
  /** From the declaration keyword to its closing `}` or `;`. */
  start: Span;
  end: Span;
}

export type Occurrence =
  | { role: 'decl'; decl: DeclInfo }
  | { role: 'type'; name: string; segment: number; typeRef: ast.TypeRef; message: ast.MessageDecl | null }
  | { role: 'value'; name: string; segment: number; lit: ast.NameRef; fieldType: ast.TypeRef | null; message: ast.MessageDecl | null }
  | { role: 'field'; field: ast.FieldDecl; message: ast.MessageDecl; oneof: ast.OneofDecl | null }
  | { role: 'oneof'; oneof: ast.OneofDecl; message: ast.MessageDecl }
  | { role: 'entry'; entry: ast.EnumEntry; enumDecl: ast.EnumDecl }
  | { role: 'rpc'; rpc: ast.RpcDecl; service: ast.ServiceDecl }
  | { role: 'attr'; attr: ast.Attribute; kind: string }
  | { role: 'package' }
  | { role: 'id'; message: ast.MessageDecl }
  | { role: 'import'; imp: ast.ImportDecl };

export interface StagedDiagnostic extends Diagnostic {
  stage: 'parse' | 'lower' | 'editor';
}

export interface Analysis {
  uri: string;
  text: string;
  lines: string[];
  file: ast.File;
  tokens: Token[];
  /** Syntax diagnostics only. */
  syntax: Diagnostic[];
  decls: DeclInfo[];
  /** Occurrences keyed by token index. */
  occurrences: Map<number, Occurrence>;
  /** Written in the old proto-style syntax (struct-frame migrate converts it). */
  legacy: boolean;
}

// Same test as generate.looks_like_legacy_syntax.
const LEGACY_MARKERS = /^\s*(?:option\s+[\w().]+\s*=|repeated\s+\w|syntax\s*=|message\s+\w+\s*\{)/m;
const COMMENTS_RE = /\/\/[^\n]*|\/\*[\s\S]*?\*\//g;

export function looksLikeLegacySyntax(text: string): boolean {
  return LEGACY_MARKERS.test(text.replace(COMMENTS_RE, ''));
}

const key = (line: number, col: number): string => `${line}:${col}`;

export function tokenSpan(tok: Token): Span {
  return { line: tok.pos.line, col: tok.pos.col, length: Math.max(1, cpLength(tok.text)) };
}

export function analyse(uri: string, text: string): Analysis {
  const { file, sink, tokens } = parseText(text);
  const lines = text.split('\n').map(l => l.replace(/\r$/, ''));
  const a: Analysis = {
    uri, text, lines, file, tokens, syntax: sink.diagnostics, decls: [], occurrences: new Map(),
    legacy: looksLikeLegacySyntax(text) || sink.diagnostics.some(d => d.code === 'SF0301')
  };
  index(a);
  return a;
}

// ── Token helpers ───────────────────────────────────────────────────────────

function tokenIndexMap(tokens: Token[]): Map<string, number> {
  const out = new Map<string, number>();
  tokens.forEach((t, i) => { if (t.kind !== COMMENT && t.kind !== EOF) out.set(key(t.pos.line, t.pos.col), i); });
  return out;
}

function nextCode(tokens: Token[], i: number): number {
  let j = i + 1;
  while (j < tokens.length && tokens[j].kind === COMMENT) j++;
  return Math.min(j, tokens.length - 1);
}

/** End of a declaration that starts at token *i*: its matching `}` (or `;`). */
function declEnd(tokens: Token[], i: number): Token {
  let depth = 0;
  for (let j = i; j < tokens.length; j++) {
    const t = tokens[j];
    if (t.kind !== PUNCT) {
      if (t.kind === EOF) return tokens[Math.max(0, j - 1)];
      continue;
    }
    if (t.text === '{') depth++;
    else if (t.text === '}') {
      depth--;
      if (depth <= 0) return t;
    } else if (t.text === ';' && depth === 0) return t;
  }
  return tokens[tokens.length - 1];
}

function index(a: Analysis): void {
  const { tokens, file } = a;
  const at = tokenIndexMap(tokens);
  const pkg = file.package?.name ?? '';
  const idx = (p: { line: number; col: number }): number | undefined => at.get(key(p.line, p.col));

  /** Index of the name token after a keyword at *p*. */
  const nameAfter = (p: { line: number; col: number }): number | undefined => {
    const i = idx(p);
    if (i === undefined) return undefined;
    const j = nextCode(tokens, i);
    return tokens[j].kind === IDENT ? j : undefined;
  };

  const addDecl = (node: DeclInfo['node'], kind: DeclKind, parent: ast.MessageDecl | null, nameIdx: number | undefined): void => {
    const i = idx(node.pos);
    if (i === undefined || nameIdx === undefined) return;
    const end = declEnd(tokens, i);
    const info: DeclInfo = {
      uri: a.uri, pkg, name: node.name, kind, node, parent,
      nameSpan: tokenSpan(tokens[nameIdx]), start: tokenSpan(tokens[i]), end: tokenSpan(end)
    };
    a.decls.push(info);
    a.occurrences.set(nameIdx, { role: 'decl', decl: info });
  };

  /** Segments of a dotted name that starts at *p*. */
  const nameSegments = (p: { line: number; col: number }, name: string, mk: (segment: number) => Occurrence): void => {
    let i = idx(p);
    const parts = name.split('.');
    for (let s = 0; s < parts.length && i !== undefined; s++) {
      if (tokens[i].kind === IDENT && tokens[i].text === parts[s]) a.occurrences.set(i, mk(s));
      // skip "."
      const dot = nextCode(tokens, i);
      i = tokens[dot].text === '.' ? nextCode(tokens, dot) : undefined;
    }
  };

  const typeRef = (t: ast.TypeRef, message: ast.MessageDecl | null): void => {
    if (t.container === null) {
      nameSegments(t.pos, t.name, segment => ({ role: 'type', name: t.name, segment, typeRef: t, message }));
    } else {
      const i = idx(t.pos);
      if (i !== undefined) a.occurrences.set(i, { role: 'type', name: t.spelled, segment: 0, typeRef: t, message });
    }
    if (t.element) typeRef(t.element, message);
    if (t.size) literal(t.size, null, message);
  };

  const literal = (lit: ast.Literal, fieldType: ast.TypeRef | null, message: ast.MessageDecl | null): void => {
    switch (lit.node) {
      case 'NameRef':
        nameSegments(lit.pos, lit.name, segment => ({ role: 'value', name: lit.name, segment, lit, fieldType, message }));
        break;
      case 'Neg': literal(lit.operand, fieldType, message); break;
      case 'ArrayLit': for (const item of lit.items) literal(item, fieldType?.element ?? fieldType, message); break;
      case 'StructLit': for (const f of lit.fields) literal(f.value, null, message); break;
      default: break;
    }
  };

  const attrs = (list: ast.Attribute[], kind: string, message: ast.MessageDecl | null): void => {
    for (const attr of list) {
      const i = idx(attr.pos);
      if (i !== undefined) a.occurrences.set(i, { role: 'attr', attr, kind });
      if (attr.value && attr.name !== 'discriminator') literal(attr.value, null, message);
    }
  };

  const field = (f: ast.FieldDecl, message: ast.MessageDecl, oneof: ast.OneofDecl | null): void => {
    typeRef(f.type, message);
    const i = idx(f.name_pos);
    if (i !== undefined) a.occurrences.set(i, { role: 'field', field: f, message, oneof });
    attrs(f.attrs, 'field', message);
    if (f.default) literal(f.default, f.type, message);
  };

  const enumDecl = (e: ast.EnumDecl, parent: ast.MessageDecl | null): void => {
    addDecl(e, 'enum', parent, nameAfter(e.pos));
    for (const entry of [...e.entries, ...(e.ext_entries ?? [])]) {
      const i = idx(entry.pos);
      if (i !== undefined) a.occurrences.set(i, { role: 'entry', entry, enumDecl: e });
      if (entry.value) literal(entry.value, null, parent);
    }
  };

  if (file.package) {
    const n = nameAfter(file.package.pos);
    if (n !== undefined) a.occurrences.set(n, { role: 'package' });
    if (file.package.id) literal(file.package.id, null, null);
  }
  for (const imp of file.imports) {
    const i = idx(imp.pos);
    if (i !== undefined) {
      const j = nextCode(tokens, i);
      if (tokens[j].kind === STRING) a.occurrences.set(j, { role: 'import', imp });
    }
  }
  for (const decl of file.decls) {
    if (decl.node === 'ConstDecl') {
      addDecl(decl, 'const', null, idx(decl.name_pos));
      typeRef(decl.type, null);
      literal(decl.value, decl.type, null);
    } else if (decl.node === 'EnumDecl') {
      enumDecl(decl, null);
    } else if (decl.node === 'ServiceDecl') {
      addDecl(decl, 'service', null, nameAfter(decl.pos));
      for (const rpc of decl.rpcs) {
        const n = nameAfter(rpc.pos);
        if (n !== undefined) a.occurrences.set(n, { role: 'rpc', rpc, service: decl });
        typeRef(rpc.request, null);
        if (rpc.response) typeRef(rpc.response, null);
        attrs(rpc.attrs, 'rpc', null);
      }
    } else {
      addDecl(decl, decl.kind, null, nameAfter(decl.pos));
      if (decl.id) {
        const i = idx(decl.id.pos);
        if (i !== undefined && tokens[i].kind === INT) a.occurrences.set(i, { role: 'id', message: decl });
        else literal(decl.id, null, decl);
      }
      attrs(decl.attrs, decl.kind, decl);
      for (const m of decl.members) {
        if (m.node === 'FieldDecl') field(m, decl, null);
        else if (m.node === 'ExtensionsBlock') {
          for (const f of m.fields) if (f.node === 'FieldDecl') field(f, decl, null);
        } else if (m.node === 'EnumDecl') enumDecl(m, decl);
        else if (m.node === 'OneofDecl') {
          const n = nameAfter(m.pos);
          if (n !== undefined) a.occurrences.set(n, { role: 'oneof', oneof: m, message: decl });
          attrs(m.attrs, 'oneof', decl);
          for (const v of ast.oneofVariants(m)) field(v, decl, m);
        }
      }
    }
  }
}

/** Index of the code token covering (line, col), or of an IDENT ending right at it. */
export function tokenAt(a: Analysis, line: number, col: number): number | undefined {
  let touching: number | undefined;
  for (let i = 0; i < a.tokens.length; i++) {
    const t = a.tokens[i];
    if (t.kind === EOF) break;
    if (t.pos.line > line) break;
    if (t.kind === COMMENT || t.pos.line !== line) continue;
    const len = cpLength(t.text);
    if (col >= t.pos.col && col < t.pos.col + len) return i;
    if (col === t.pos.col + len && t.kind === IDENT) touching = i;
  }
  return touching;
}

/** The comment token that contains (line, col), if any. */
export function commentAt(a: Analysis, line: number, col: number): Token | undefined {
  for (const t of a.tokens) {
    if (t.kind !== COMMENT) continue;
    if (line < t.pos.line || line > t.end_line) continue;
    if (line === t.pos.line && col < t.pos.col) continue;
    if (t.end_line === t.pos.line && col > t.pos.col + cpLength(t.text)) continue;
    if (t.end_line !== t.pos.line && line === t.end_line) {
      const lastLine = t.text.substring(t.text.lastIndexOf('\n') + 1);
      if (col > cpLength(lastLine)) continue;
    }
    return t;
  }
  return undefined;
}

// ── The workspace: files, imports and visible declarations ──────────────────

export interface FileSource {
  /** Text of an open document or of a file on disk; undefined if neither exists. */
  read(uri: string): string | undefined;
  /** Candidate URIs for an import (in the order the compiler tries them). */
  importCandidates(importPath: string, fromUri: string): string[];
  /** Hint for an import that cannot be found (where the compiler looked). */
  importHint?(importPath: string, fromUri: string): string | null;
}

export class Workspace {
  private readonly cache = new Map<string, { text: string; analysis: Analysis }>();

  constructor(readonly source: FileSource) {}

  get(uri: string): Analysis | undefined {
    const text = this.source.read(uri);
    if (text === undefined) return undefined;
    const hit = this.cache.get(uri);
    if (hit && hit.text === text) return hit.analysis;
    const analysis = analyse(uri, text);
    this.cache.set(uri, { text, analysis });
    return analysis;
  }

  forget(uri: string): void {
    this.cache.delete(uri);
  }

  resolveImport(importPath: string, fromUri: string): string | undefined {
    for (const uri of this.source.importCandidates(importPath, fromUri)) {
      if (this.source.read(uri) !== undefined) return uri;
    }
    return undefined;
  }

  /** This file and every file it imports, transitively (in import order). */
  reachable(uri: string): Analysis[] {
    const out: Analysis[] = [];
    const seen = new Set<string>();
    const visit = (u: string): void => {
      if (seen.has(u)) return;
      seen.add(u);
      const a = this.get(u);
      if (!a) return;
      out.push(a);
      for (const imp of a.file.imports) {
        const target = this.resolveImport(imp.path, u);
        if (target) visit(target);
      }
    };
    visit(uri);
    return out;
  }

  /** Declarations visible from *uri*: its own and those of the files it imports. */
  visibleDecls(uri: string): DeclInfo[] {
    return this.reachable(uri).flatMap(a => a.decls);
  }

  /** Full diagnostics of a file: syntax, then (without syntax errors) the compiler's checks. */
  diagnostics(uri: string): StagedDiagnostic[] {
    const a = this.get(uri);
    if (!a) return [];
    const out: StagedDiagnostic[] = a.syntax.map(d => ({ ...d, stage: 'parse' }));
    if (a.syntax.some(d => d.severity === 'error') || a.file.package === null) return out;
    const lowered = new DiagnosticSink();
    checkFile(a.file, lowered, {
      key: uri,
      resolve: (importPath, fromKey): ResolvedImport | null => {
        const target = this.resolveImport(importPath, fromKey ?? uri);
        const imported = target ? this.get(target) : undefined;
        if (!target || !imported) return null;
        return { key: target, file: imported.file, hasErrors: imported.syntax.some(d => d.severity === 'error') };
      },
      importHint: (importPath, fromKey) => this.source.importHint?.(importPath, fromKey ?? uri) ?? null
    });
    out.push(...lowered.diagnostics.map(d => ({ ...d, stage: 'lower' as const })));
    // The compiler would stop at the first failing stage; the editor shows its own checks
    // (unknown types, duplicate ids) whenever the file parses.
    const extra = new DiagnosticSink();
    editorChecks(a.file, extra, this.typeIndex(uri));
    out.push(...extra.diagnostics.map(d => ({ ...d, stage: 'editor' as const })));
    return out;
  }

  typeIndex(uri: string): TypeIndex {
    const reachable = this.reachable(uri);
    const types = new Map<string, Map<string, string>>();
    for (const a of reachable) {
      if (!a.file.package) continue;
      const pkg = a.file.package.name;
      let m = types.get(pkg);
      if (!m) { m = new Map(); types.set(pkg, m); }
      for (const d of a.decls) if (d.parent === null && d.kind !== 'const' && d.kind !== 'service') m.set(d.name, d.kind);
    }
    return { types: pkg => types.get(pkg), visiblePackages: [...types.keys()] };
  }

  /** The declaration a type name refers to, seen from *uri* (inside *message*). */
  resolveType(uri: string, name: string, message: ast.MessageDecl | null): DeclInfo | undefined {
    const visible = this.visibleDecls(uri).filter(d => d.kind !== 'const' && d.kind !== 'service');
    const dot = name.indexOf('.');
    if (dot < 0) {
      if (message) {
        const nested = visible.find(d => d.parent === message && d.name === name);
        if (nested) return nested;
      }
      const own = this.get(uri)?.file.package?.name;
      return visible.find(d => d.parent === null && d.name === name && d.pkg === own)
        ?? visible.find(d => d.parent === null && d.name === name);
    }
    const pkg = name.substring(0, dot);
    const bare = name.substring(dot + 1);
    return visible.find(d => d.parent === null && d.pkg === pkg && d.name === bare);
  }

  /** The const or enum entry a value name refers to. */
  resolveValue(uri: string, name: string, fieldType: ast.TypeRef | null, message: ast.MessageDecl | null):
    { decl: DeclInfo; entry?: ast.EnumEntry } | undefined {
    const visible = this.visibleDecls(uri);
    const own = this.get(uri)?.file.package?.name;
    const parts = name.split('.');
    const constIn = (pkg: string | undefined, n: string): DeclInfo | undefined =>
      visible.find(d => d.kind === 'const' && d.name === n && (pkg === undefined || d.pkg === pkg));
    const entryOf = (d: DeclInfo | undefined, n: string): { decl: DeclInfo; entry: ast.EnumEntry } | undefined => {
      if (!d || d.node.node !== 'EnumDecl') return undefined;
      const e = d.node;
      const entry = [...e.entries, ...(e.ext_entries ?? [])].find(x => x.name === n);
      return entry ? { decl: d, entry } : undefined;
    };
    if (parts.length === 1) {
      const c = constIn(own, name) ?? undefined;
      if (c) return { decl: c };
      const t = fieldType && fieldType.container === null ? this.resolveType(uri, fieldType.name, message) : undefined;
      const hit = entryOf(t, name);
      if (hit) return hit;
      for (const d of visible) {
        const any = entryOf(d, name);
        if (any) return any;
      }
      return undefined;
    }
    if (parts.length === 2) {
      const c = constIn(parts[0], parts[1]);
      if (c) return { decl: c };
      return entryOf(this.resolveType(uri, parts[0], message), parts[1]);
    }
    return entryOf(this.resolveType(uri, `${parts[0]}.${parts[1]}`, message), parts[2]);
  }
}

// ── Rendering ───────────────────────────────────────────────────────────────

/** Source text of a declaration (at most *maxLines* lines). */
export function declSource(a: Analysis, d: DeclInfo, maxLines = 40): string {
  const first = d.start.line - 1;
  const last = d.end.line - 1;
  const lines = a.lines.slice(first, Math.min(last, first + maxLines - 1) + 1);
  const indent = Math.min(...lines.filter(l => l.trim()).map(l => l.length - l.trimStart().length));
  const body = lines.map(l => l.substring(Number.isFinite(indent) ? indent : 0));
  if (last - first + 1 > maxLines) body.push('  ...');
  return body.join('\n');
}

/** The magic-bytes type code of a non-enum embedded type (generate.calculate_magic_numbers). */
export function typeNameCode(name: string): number {
  let sum = 0;
  for (const ch of name) sum += ch.codePointAt(0)!;
  return sum % 256;
}

export { Token, IDENT, PUNCT, STRING, COMMENT, EOF, INT };
