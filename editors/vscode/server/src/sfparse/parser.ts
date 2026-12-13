// Recursive-descent parser of the struct-frame schema language: a line-by-line port of
// src/struct_frame/schema/parser.py (the reference; its docstring has the grammar).
// The tree, the comment placement and every diagnostic match the Python parser
// (checked by __tests__/sfparse.test.ts against tests/schema_corpus).
import * as ast from './ast';
import { DiagnosticSink, Position, pos } from './diagnostics';
import { COMMENT, EOF, FLOAT, IDENT, INT, PUNCT, STRING, Token, cpLength, endCol, tokenize } from './lexer';
import { CONTAINER_TYPES } from '../facts';

export const LEGACY_HINT = 'this looks like the old proto-style syntax; convert it with: struct-frame migrate FILE --in-place';

/** Thrown after a syntax error to unwind to the nearest recovery point. */
class Sync extends Error {}

class Scope {
  pending: Token[] = [];
  constructor(public target: ast.Comments | null) {}

  feed(comments: Token[]): void {
    for (const c of comments) {
      if (c.inline && this.target !== null) this.target.after.push(c);
      else this.pending.push(c);
    }
  }

  take(): Token[] {
    const out = this.pending;
    this.pending = [];
    return out;
  }

  declared(comments: ast.Comments | null): void {
    this.target = comments;
  }
}

type Spaced = { blank_before?: boolean; pos: Position };

export class Parser {
  private i = 0;
  private legacyReported = false;
  private mid: Token[] = [];

  constructor(private readonly toks: Token[], private readonly sink: DiagnosticSink) {}

  // ── token access ──────────────────────────────────────────────────────────

  private tok(j: number): Token {
    return this.toks[Math.min(j, this.toks.length - 1)];
  }

  peek(ahead = 0): Token {
    let j = this.i;
    while (this.tok(j).kind === COMMENT) j++;
    while (ahead) {
      j++;
      while (this.tok(j).kind === COMMENT) j++;
      ahead--;
    }
    return this.tok(j);
  }

  /** Consume the next code token. Comments skipped here are mid-declaration. */
  next(): Token {
    let j = this.i;
    while (this.toks[j].kind === COMMENT) {
      this.mid.push(this.toks[j]);
      j++;
    }
    const tok = this.toks[j];
    if (tok.kind !== EOF) j++;
    this.i = j;
    return tok;
  }

  /** Comments between the previous code token and the next one. */
  private boundary(): Token[] {
    const out: Token[] = [];
    while (this.toks[this.i].kind === COMMENT) {
      out.push(this.toks[this.i]);
      this.i++;
    }
    return out;
  }

  private at(text: string, ahead = 0): boolean {
    const tok = this.peek(ahead);
    return (tok.kind === PUNCT || tok.kind === IDENT) && tok.text === text;
  }

  private accept(text: string): Token | null {
    return this.at(text) ? this.next() : null;
  }

  private expect(text: string, what?: string): Token {
    const tok = this.peek();
    if ((tok.kind === PUNCT || tok.kind === IDENT) && tok.text === text) return this.next();
    return this.unexpected(tok, what === undefined ? `'${text}'` : what);
  }

  private expectIdent(what = 'a name'): Token {
    const tok = this.peek();
    if (tok.kind === IDENT) return this.next();
    return this.unexpected(tok, what);
  }

  private unexpected(tok: Token, expected: string, hint: string | null = null): never {
    const found = tok.kind === EOF ? 'end of file' : `'${tok.text}'`;
    this.sink.error('SF0201', `expected ${expected}, found ${found}`, tok.pos, Math.max(1, cpLength(tok.text)), hint);
    throw new Sync();
  }

  private legacy(tok: Token, message: string): never {
    this.sink.error('SF0301', message, tok.pos, Math.max(1, cpLength(tok.text)), LEGACY_HINT);
    this.legacyReported = true;
    throw new Sync();
  }

  /** Skip to just after the next ';' (or to the next '}' at this depth). */
  private recover(stopAtClose = true): void {
    let depth = 0;
    for (;;) {
      const tok = this.peek();
      if (tok.kind === EOF) return;
      if (tok.kind === PUNCT) {
        if (tok.text === '{' || tok.text === '[' || tok.text === '(') {
          depth++;
        } else if (tok.text === ')' || tok.text === ']') {
          depth = Math.max(0, depth - 1);
        } else if (tok.text === '}') {
          if (depth === 0) {
            if (stopAtClose) return;
            this.next();
            return;
          }
          depth--;
          if (depth === 0) {
            this.next();
            this.accept(';');
            return;
          }
        } else if (tok.text === ';' && depth === 0) {
          this.next();
          return;
        }
      }
      this.next();
    }
  }

  // ── blank lines ───────────────────────────────────────────────────────────

  /** Last line of the most recently consumed token (code or comment). */
  private prevEndLine(): number {
    const j = this.i - 1;
    if (j < 0) return 0;
    const tok = this.toks[j];
    return tok.kind === COMMENT ? tok.end_line : tok.pos.line;
  }

  /** Hand the next boundary comments to *scope*; returns the line where the previous
   * element ended (after any same-line comments), for blank-line detection. */
  private feed(scope: Scope): number {
    let prev = this.prevEndLine();
    const comments = this.boundary();
    for (const c of comments) {
      if (!c.inline) break;
      prev = c.end_line;
    }
    scope.feed(comments);
    return prev;
  }

  private static gap(node: Spaced, prevLine: number, before: Token[]): void {
    const first = before.length ? before[0].pos.line : node.pos.line;
    node.blank_before = prevLine > 0 && first - prevLine > 1;
  }

  // ── comment distribution ──────────────────────────────────────────────────

  private beginDecl(): void {
    this.mid = [];
  }

  /** Mid-declaration comments go after the declaration; doc ones are reported. */
  private endDecl(nodeComments: ast.Comments): void {
    for (const c of this.mid) {
      if (c.doc) {
        this.sink.warning('SF0311', 'doc comment inside a declaration documents nothing', c.pos, 3,
          'move it to the line above the declaration');
      }
      nodeComments.after.push(c);
    }
    this.mid = [];
  }

  // ── file ──────────────────────────────────────────────────────────────────

  parseFile(path: string | null): ast.File {
    this.mid = [];
    const f: ast.File = { node: 'File', path, package: null, imports: [], decls: [], header: [], dangling: [] };
    f.header = this.boundary();
    let tok = this.peek();
    if (tok.kind === IDENT && tok.text === 'syntax') {
      try {
        this.legacy(tok, "'syntax' declarations are not part of the struct-frame language");
      } catch (e) {
        if (!(e instanceof Sync)) throw e;
        this.recover(false);
        f.header.push(...this.boundary());
        tok = this.peek();
      }
    }
    if (!(tok.kind === IDENT && tok.text === 'package')) {
      if (tok.kind === EOF) {
        this.sink.error('SF0302', "empty schema: expected 'package NAME;'", tok.pos);
        return f;
      }
      this.sink.error('SF0302', "a schema must start with 'package NAME;'", tok.pos, Math.max(1, cpLength(tok.text)));
    } else {
      try {
        this.beginDecl();
        f.package = this.parsePackage();
        this.endDecl(f.package.comments);
      } catch (e) {
        if (!(e instanceof Sync)) throw e;
        this.recover(false);
      }
    }
    const scope = new Scope(f.package ? f.package.comments : null);
    let seenDecl = false;
    for (;;) {
      const gap = this.feed(scope);
      const next = this.peek();
      if (next.kind === EOF) break;
      try {
        this.beginDecl();
        const before = scope.take();
        const node = this.parseTop(next);
        node.comments.before = [...before, ...node.comments.before];
        this.endDecl(node.comments);
        if (node.node === 'ImportDecl') {
          if (seenDecl) this.sink.error('SF0303', 'imports must come before declarations', node.pos, 6);
          f.imports.push(node);
          Parser.gap(node, gap, node.comments.before);
          for (const c of node.comments.before) {
            if (c.doc) {
              this.sink.warning('SF0312', "doc comment before 'import' documents nothing", c.pos, 3,
                'use // for a private comment');
            }
          }
        } else {
          seenDecl = true;
          f.decls.push(node);
        }
        Parser.gap(node, gap, node.comments.before);
        scope.declared(node.comments);
      } catch (e) {
        if (!(e instanceof Sync)) throw e;
        this.recover(false);
        scope.declared(null);
      }
    }
    f.dangling = scope.take();
    this.danglingDocs(f.dangling);
    return f;
  }

  private danglingDocs(comments: Token[]): void {
    for (const c of comments) {
      if (c.doc) {
        this.sink.warning('SF0313', 'doc comment documents nothing', c.pos, 3,
          'put it directly above a declaration, or use // for a private comment');
      }
    }
  }

  private parsePackage(): ast.PackageDecl {
    const kw = this.next();
    const name = this.expectIdent('a package name');
    if (this.at('.')) {
      this.sink.error('SF0304', 'package names are single identifiers', this.peek().pos, 1,
        'use an underscore: package robot_sensors;');
      throw new Sync();
    }
    const pkg: ast.PackageDecl = { node: 'PackageDecl', name: name.text, pos: kw.pos, id: null, comments: ast.comments() };
    if (this.accept('@')) pkg.id = this.parseValue();
    this.semicolon();
    return pkg;
  }

  private parseTop(tok: Token): ast.Decl | ast.ImportDecl {
    const word = tok.kind === IDENT ? tok.text : null;
    if (word === 'package') {
      this.sink.error('SF0302', "only one 'package' declaration is allowed per file", tok.pos, 7);
      throw new Sync();
    }
    if (word === 'import') {
      const kw = this.next();
      const path = this.peek();
      if (path.kind !== STRING) this.unexpected(path, 'a quoted file name');
      this.next();
      this.semicolon();
      return { node: 'ImportDecl', path: path.value as string, pos: kw.pos, comments: ast.comments() };
    }
    if (word === 'const') return this.parseConst();
    if (word === 'enum') return this.parseEnum();
    if (word === 'message' || word === 'struct') return this.parseMessage();
    if (word === 'service') return this.parseService();
    if (word === 'option') {
      this.legacy(tok, "'option' statements are not part of the struct-frame language " +
        "(use 'package NAME @ID;' for a package id)");
    }
    if (word === 'syntax' || word === 'edition') {
      this.legacy(tok, `'${word}' declarations are not part of the struct-frame language`);
    }
    return this.unexpected(tok, 'a declaration (message, struct, enum, const, service or import)');
  }

  // ── declarations ──────────────────────────────────────────────────────────

  private parseConst(): ast.ConstDecl {
    const kw = this.next();
    const tok = this.peek();
    let typ: ast.TypeRef;
    if (tok.kind === IDENT && (tok.text === 'string' || tok.text === 'bytes') && !this.at('<', 1)) {
      this.next(); // a string constant has no capacity
      typ = typeRef(tok.text, tok.pos, tok.text);
    } else {
      typ = this.parseType();
    }
    const name = this.expectIdent('a constant name');
    this.expect('=');
    const value = this.parseValue();
    this.semicolon();
    return { node: 'ConstDecl', type: typ, name: name.text, value, pos: kw.pos, name_pos: name.pos, comments: ast.comments() };
  }

  private parseEnum(): ast.EnumDecl {
    const kw = this.next();
    const name = this.expectIdent('an enum name');
    const node: ast.EnumDecl = {
      node: 'EnumDecl', name: name.text, pos: kw.pos, entries: [], ext_entries: null, attrs: [],
      comments: ast.comments(), dangling: [], ext_pos: null, ext_comments: ast.comments(), ext_dangling: []
    };
    if (this.at('[')) node.attrs = this.parseAttrs();
    this.expect('{');
    const scope = new Scope(node.comments);
    this.endDecl(node.comments);
    node.dangling = this.enumBody(node.entries, scope, true, node);
    this.expect('}');
    this.closingSemicolon();
    return node;
  }

  private enumBody(entries: ast.EnumEntry[], scope: Scope, allowExt: boolean, node: ast.EnumDecl): Token[] {
    for (;;) {
      const gap = this.feed(scope);
      const tok = this.peek();
      if (tok.kind === EOF || this.at('}')) break;
      try {
        this.beginDecl();
        const before = scope.take();
        if (allowExt && this.at('extensions') && this.at('{', 1)) {
          const extKw = this.next();
          this.next();
          if (node.ext_entries !== null) {
            this.sink.error('SF0305', "only one 'extensions' block is allowed per scope", extKw.pos, 10);
          }
          node.ext_entries = [];
          node.ext_pos = extKw.pos;
          node.ext_comments.before = before;
          const extScope = new Scope(node.ext_comments);
          this.endDecl(node.ext_comments);
          node.ext_dangling = this.enumBody(node.ext_entries, extScope, false, node);
          this.expect('}');
          node.ext_blank_before = gap > 0 && (before.length ? before[0].pos.line : extKw.pos.line) - gap > 1;
          scope.declared(node.ext_comments);
          continue;
        }
        if (tok.kind === IDENT && tok.text === 'option') {
          this.legacy(tok, "'option' statements are not part of the struct-frame language");
        }
        const entry = this.parseEnumEntry();
        entry.comments.before = [...before, ...entry.comments.before];
        this.endDecl(entry.comments);
        entries.push(entry);
        Parser.gap(entry, gap, entry.comments.before);
        scope.declared(entry.comments);
      } catch (e) {
        if (!(e instanceof Sync)) throw e;
        this.recover();
        scope.declared(null);
      }
    }
    const dangling = scope.take();
    this.danglingDocs(dangling);
    return dangling;
  }

  private parseEnumEntry(): ast.EnumEntry {
    const name = this.expectIdent('an enum entry name');
    let value: ast.Literal | null = null;
    if (this.accept('=')) {
      value = this.parseValue();
    } else {
      this.sink.error('SF0306', `enum entry '${name.text}' needs a value`, name.pos, cpLength(name.text),
        `write ${name.text} = N; (enum values are always explicit)`);
    }
    this.semicolon();
    return { node: 'EnumEntry', name: name.text, value, pos: name.pos, comments: ast.comments() };
  }

  private parseMessage(): ast.MessageDecl {
    const kw = this.next();
    const name = this.expectIdent(`a ${kw.text} name`);
    const node: ast.MessageDecl = {
      node: 'MessageDecl', kind: kw.text as 'message' | 'struct', name: name.text, pos: kw.pos, id: null,
      attrs: [], members: [], comments: ast.comments(), dangling: []
    };
    if (this.at('@')) {
      const at = this.next();
      const value = this.parseValue();
      if (kw.text === 'struct') {
        this.sink.error('SF0307', `struct ${name.text} cannot have an id`, at.pos, 1,
          `use 'message ${name.text} @ID' for a type that is sent on its own`);
      } else {
        node.id = value;
      }
    } else if (kw.text === 'message') {
      this.sink.error('SF0307', `message ${name.text} needs an id: message ${name.text} @ID { ... }`,
        name.pos, cpLength(name.text),
        "use 'struct' for a type that is only embedded in other messages" +
        (this.legacyReported ? '' : `; if this file uses the old syntax: ${LEGACY_HINT}`));
      this.legacyReported = true;
    }
    if (this.at('[')) node.attrs = this.parseAttrs();
    this.expect('{');
    this.endDecl(node.comments);
    const scope = new Scope(node.comments);
    node.dangling = this.members(node.members, scope, true);
    this.expect('}');
    this.closingSemicolon();
    return node;
  }

  private members(members: ast.Member[], scope: Scope, allowExt: boolean): Token[] {
    for (;;) {
      const gap = this.feed(scope);
      const tok = this.peek();
      if (tok.kind === EOF || this.at('}')) break;
      try {
        this.beginDecl();
        const before = scope.take();
        const node = this.parseMember(tok, allowExt);
        node.comments.before = [...before, ...node.comments.before];
        this.endDecl(node.comments);
        members.push(node);
        Parser.gap(node, gap, node.comments.before);
        scope.declared(node.comments);
      } catch (e) {
        if (!(e instanceof Sync)) throw e;
        this.recover();
        scope.declared(null);
      }
    }
    const dangling = scope.take();
    this.danglingDocs(dangling);
    return dangling;
  }

  private parseMember(tok: Token, allowExt: boolean): ast.Member {
    const word = tok.kind === IDENT ? tok.text : null;
    if (word === 'oneof' && this.peek(1).kind === IDENT && (this.at('{', 2) || this.at('[', 2))) return this.parseOneof();
    if (word === 'enum' && this.peek(1).kind === IDENT && (this.at('{', 2) || this.at('[', 2))) return this.parseEnum();
    if (word === 'extensions' && this.at('{', 1)) {
      const kw = this.next();
      this.next();
      const block: ast.ExtensionsBlock = { node: 'ExtensionsBlock', pos: kw.pos, fields: [], comments: ast.comments(), dangling: [] };
      if (!allowExt) this.sink.error('SF0305', "'extensions' blocks cannot be nested", kw.pos, 10);
      this.endDecl(block.comments);
      const scope = new Scope(block.comments);
      block.dangling = this.members(block.fields, scope, false);
      this.expect('}');
      for (const m of block.fields) {
        if (m.node !== 'FieldDecl') {
          this.sink.error('SF0305', "an 'extensions' block of a message holds only fields", m.pos, 5);
        }
      }
      return block;
    }
    if ((word === 'message' || word === 'struct') && this.peek(1).kind === IDENT) {
      this.sink.error('SF0308', `nested ${word} declarations are not supported`, tok.pos, cpLength(word),
        `declare the ${word} at package level`);
      throw new Sync();
    }
    if (word === 'option') {
      this.legacy(tok, "'option' statements are not part of the struct-frame language " +
        "(write the id as 'message Name @ID' and other options as [attributes])");
    }
    if (word === 'repeated' && this.peek(1).kind === IDENT && this.peek(2).kind === IDENT) {
      this.legacy(tok, "'repeated' is not part of the struct-frame language (use array<T, N> or vector<T, N>)");
    }
    if (word === 'map' || word === 'reserved' || word === 'optional' || word === 'required') {
      this.sink.error('SF0309', `'${word}' is not supported by struct-frame`, tok.pos, cpLength(word));
      throw new Sync();
    }
    return this.parseField(true);
  }

  private parseField(allowDefault: boolean): ast.FieldDecl {
    const start = this.peek();
    const typ = this.parseType();
    const name = this.expectIdent('a field name');
    const node: ast.FieldDecl = {
      node: 'FieldDecl', type: typ, name: name.text, pos: start.pos, name_pos: name.pos, attrs: [], default: null,
      comments: ast.comments()
    };
    if (this.at('[')) node.attrs = this.parseAttrs();
    if (this.at('=')) {
      const eq = this.next();
      const value = this.parseValue();
      if (allowDefault) node.default = value;
      else this.sink.error('SF0405', 'oneof variants cannot have default values', eq.pos, 1);
      if (this.at('[')) {
        const attrs = this.parseAttrs();
        this.sink.error('SF0310', 'attributes go before the default value',
          attrs.length ? attrs[0].pos : this.peek().pos, 1,
          `write: ${typ.spelled || typ.name} ${name.text} [${attrs.length ? attrs[0].name : '...'}] = ...;`);
        node.attrs.push(...attrs);
      }
    }
    this.semicolon();
    return node;
  }

  private parseOneof(): ast.OneofDecl {
    const kw = this.next();
    const name = this.expectIdent('a oneof name');
    const node: ast.OneofDecl = {
      node: 'OneofDecl', name: name.text, pos: kw.pos, attrs: [], variants: [], ext_variants: null,
      comments: ast.comments(), dangling: [], ext_pos: null, ext_comments: ast.comments(), ext_dangling: []
    };
    if (this.at('[')) node.attrs = this.parseAttrs();
    this.expect('{');
    this.endDecl(node.comments);
    const scope = new Scope(node.comments);
    node.dangling = this.variants(node, node.variants, scope, true);
    this.expect('}');
    this.closingSemicolon();
    return node;
  }

  private variants(node: ast.OneofDecl, variants: ast.FieldDecl[], scope: Scope, allowExt: boolean): Token[] {
    for (;;) {
      const gap = this.feed(scope);
      const tok = this.peek();
      if (tok.kind === EOF || this.at('}')) break;
      try {
        this.beginDecl();
        const before = scope.take();
        if (this.at('extensions') && this.at('{', 1)) {
          const kw = this.next();
          this.next();
          if (!allowExt) {
            this.sink.error('SF0305', "'extensions' blocks cannot be nested", kw.pos, 10);
          } else if (node.ext_variants !== null) {
            this.sink.error('SF0305', "only one 'extensions' block is allowed per scope", kw.pos, 10);
          }
          // Python: `node.ext_variants = node.ext_variants or []` (an empty list is replaced).
          node.ext_variants = node.ext_variants && node.ext_variants.length ? node.ext_variants : [];
          node.ext_pos = kw.pos;
          node.ext_comments.before = before;
          this.endDecl(node.ext_comments);
          const extScope = new Scope(node.ext_comments);
          node.ext_dangling = this.variants(node, node.ext_variants, extScope, false);
          this.expect('}');
          node.ext_blank_before = gap > 0 && (before.length ? before[0].pos.line : kw.pos.line) - gap > 1;
          scope.declared(node.ext_comments);
          continue;
        }
        if (tok.kind === IDENT && tok.text === 'option') {
          this.legacy(tok, "'option' statements are not part of the struct-frame language " +
            '(write oneof options as [attributes])');
        }
        const v = this.parseField(false);
        v.comments.before = [...before, ...v.comments.before];
        this.endDecl(v.comments);
        variants.push(v);
        Parser.gap(v, gap, v.comments.before);
        scope.declared(v.comments);
      } catch (e) {
        if (!(e instanceof Sync)) throw e;
        this.recover();
        scope.declared(null);
      }
    }
    const dangling = scope.take();
    this.danglingDocs(dangling);
    return dangling;
  }

  private parseService(): ast.ServiceDecl {
    const kw = this.next();
    const name = this.expectIdent('a service name');
    const node: ast.ServiceDecl = { node: 'ServiceDecl', name: name.text, pos: kw.pos, rpcs: [], comments: ast.comments(), dangling: [] };
    this.expect('{');
    this.endDecl(node.comments);
    const scope = new Scope(node.comments);
    for (;;) {
      const gap = this.feed(scope);
      const tok = this.peek();
      if (tok.kind === EOF || this.at('}')) break;
      try {
        this.beginDecl();
        const before = scope.take();
        const rpc = this.parseRpc();
        rpc.comments.before = [...before, ...rpc.comments.before];
        this.endDecl(rpc.comments);
        node.rpcs.push(rpc);
        Parser.gap(rpc, gap, rpc.comments.before);
        scope.declared(rpc.comments);
      } catch (e) {
        if (!(e instanceof Sync)) throw e;
        this.recover();
        scope.declared(null);
      }
    }
    node.dangling = scope.take();
    this.danglingDocs(node.dangling);
    this.expect('}');
    this.closingSemicolon();
    return node;
  }

  private parseRpc(): ast.RpcDecl {
    const kw = this.expect('rpc', "'rpc'");
    const name = this.expectIdent('an rpc name');
    this.expect('(');
    const request = this.parseType();
    this.expect(')');
    let response: ast.TypeRef | null = null;
    if (this.accept('->')) response = this.parseType();
    const node: ast.RpcDecl = { node: 'RpcDecl', name: name.text, request, response, pos: kw.pos, attrs: [], comments: ast.comments() };
    if (this.at('[')) node.attrs = this.parseAttrs();
    this.semicolon();
    return node;
  }

  // ── types, attributes, values ─────────────────────────────────────────────

  private parseName(what = 'a type name'): [string, Position] {
    const first = this.expectIdent(what);
    const parts = [first.text];
    while (this.at('.') && this.peek(1).kind === IDENT) {
      this.next();
      parts.push(this.next().text);
    }
    return [parts.join('.'), first.pos];
  }

  private parseType(): ast.TypeRef {
    const tok = this.peek();
    if (tok.kind !== IDENT) this.unexpected(tok, 'a type');
    const info = Object.prototype.hasOwnProperty.call(CONTAINER_TYPES, tok.text) ? CONTAINER_TYPES[tok.text] : undefined;
    if (info !== undefined && this.at('<', 1)) {
      this.next();
      this.next();
      const node = typeRef(info.canonical, tok.pos, tok.text, info.canonical);
      if (info.element === 'elements') {
        node.element = this.parseType();
        this.expect(',', "',' and the element count");
      }
      node.size = this.parseSize();
      this.expect('>', "'>'");
      return node;
    }
    if ((tok.text === 'string' || tok.text === 'bytes') && !this.at('<', 1)) {
      this.sink.error('SF0320', `'${tok.text}' needs a capacity`, tok.pos, cpLength(tok.text),
        `write ${tok.text}<N> (up to N bytes) or fixed_${tok.text}<N> (exactly N)`);
      this.next();
      const node = typeRef(tok.text, tok.pos, tok.text, tok.text);
      node.size = { node: 'IntLit', value: 1n, pos: tok.pos, text: '' };
      return node;
    }
    if (['array', 'arr', 'vector', 'vec', 'fixed_string', 'fstring', 'fixed_bytes', 'fbytes'].includes(tok.text) && !this.at('<', 1)) {
      this.sink.error('SF0320', `'${tok.text}' needs type parameters`, tok.pos, cpLength(tok.text),
        'e.g. array<uint8, 8>, vector<uint8, 100>, fixed_string<16>');
      throw new Sync();
    }
    const [name, at] = this.parseName();
    return typeRef(name, at, name);
  }

  private parseSize(): ast.Literal {
    const tok = this.peek();
    if (tok.kind === INT) {
      this.next();
      return { node: 'IntLit', value: tok.value as bigint, pos: tok.pos, text: tok.text };
    }
    if (tok.kind === IDENT) {
      const [name, at] = this.parseName('a size');
      return { node: 'NameRef', name, pos: at };
    }
    if (tok.kind === PUNCT && (tok.text === '<' || tok.text === '=')) {
      this.unexpected(tok, 'a size', "sizes have no '<=': vector<T, N> holds up to N elements, array<T, N> exactly N");
    }
    return this.unexpected(tok, 'a size (an integer or a constant)');
  }

  private parseAttrs(): ast.Attribute[] {
    this.expect('[');
    const attrs: ast.Attribute[] = [];
    while (!this.at(']')) {
      const name = this.expectIdent('an attribute name');
      let value: ast.Literal | null = null;
      if (this.accept('=')) value = this.parseValue();
      attrs.push({ node: 'Attribute', name: name.text, value, pos: name.pos });
      if (!this.accept(',')) break;
    }
    this.expect(']', "',' or ']'");
    return attrs;
  }

  private parseValue(): ast.Literal {
    const tok = this.peek();
    if (tok.kind === INT) {
      this.next();
      return { node: 'IntLit', value: tok.value as bigint, pos: tok.pos, text: tok.text };
    }
    if (tok.kind === FLOAT) {
      this.next();
      return { node: 'FloatLit', value: tok.value as number, pos: tok.pos, text: tok.text };
    }
    if (tok.kind === STRING) {
      this.next();
      return { node: 'StrLit', value: tok.value as string, pos: tok.pos, text: tok.text };
    }
    if (tok.kind === IDENT) {
      if (tok.text === 'true' || tok.text === 'false') {
        this.next();
        return { node: 'BoolLit', value: tok.text === 'true', pos: tok.pos };
      }
      const [name, at] = this.parseName('a value');
      return { node: 'NameRef', name, pos: at };
    }
    if (tok.kind === PUNCT && tok.text === '-') {
      this.next();
      return { node: 'Neg', operand: this.parseValue(), pos: tok.pos };
    }
    if (tok.kind === PUNCT && tok.text === '[') {
      this.next();
      const items: ast.Literal[] = [];
      while (!this.at(']')) {
        items.push(this.parseValue());
        if (!this.accept(',')) break;
      }
      this.expect(']', "',' or ']'");
      return { node: 'ArrayLit', items, pos: tok.pos };
    }
    if (tok.kind === PUNCT && tok.text === '{') {
      this.next();
      const fields: ast.StructLitField[] = [];
      while (!this.at('}')) {
        const fname = this.expectIdent('a field name');
        this.expect(':');
        fields.push({ node: 'StructLitField', name: fname.text, value: this.parseValue(), pos: fname.pos });
        if (!this.accept(',')) break;
      }
      this.expect('}', "',' or '}'");
      return { node: 'StructLit', fields, pos: tok.pos };
    }
    return this.unexpected(tok, 'a value');
  }

  // ── punctuation ───────────────────────────────────────────────────────────

  private semicolon(): void {
    const tok = this.peek();
    if (tok.kind === PUNCT && tok.text === ';') {
      this.next();
      return;
    }
    const prev = this.i ? this.toks[this.i - 1] : tok;
    // Report at the end of the previous token: that is where the ';' is missing.
    const at = prev.kind !== EOF ? pos(prev.pos.line, endCol(prev)) : tok.pos;
    const found = tok.kind === EOF ? 'end of file' : `'${tok.text}'`;
    this.sink.error('SF0202', `expected ';', found ${found}`, at, 1);
    throw new Sync();
  }

  private closingSemicolon(): void {
    // `};` is tolerated; the formatter drops the ';'.
    if (this.at(';')) this.next();
  }
}

function typeRef(name: string, at: Position, spelled: string, container: string | null = null): ast.TypeRef {
  return { node: 'TypeRef', name, pos: at, spelled, container, element: null, size: null };
}

export interface ParseResult {
  file: ast.File;
  sink: DiagnosticSink;
  tokens: Token[];
}

/** Parse schema text. Check `sink.errors`. */
export function parseText(text: string, path: string | null = null, sink: DiagnosticSink = new DiagnosticSink()): ParseResult {
  const tokens = tokenize(text, sink);
  const file = new Parser(tokens, sink).parseFile(path);
  return { file, sink, tokens };
}
