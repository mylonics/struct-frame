// Language server for struct-frame schemas (.sf).
//
// Parsing, diagnostics and name resolution come from sfparse/ (a TypeScript port of the
// compiler's front end in src/struct_frame/schema/) through analysis.ts. This file only
// adapts them to LSP: positions are converted from the front end's 1-based code-point
// columns to LSP's 0-based UTF-16 offsets at the edges.
import {
  createConnection, TextDocuments, ProposedFeatures, InitializeParams, DidChangeConfigurationNotification,
  CompletionItem, CompletionItemKind, InsertTextFormat, TextDocumentPositionParams, TextDocumentSyncKind,
  InitializeResult, Location, Range, Position, Hover, MarkupKind, DocumentSymbol, SymbolKind, SymbolInformation,
  Definition, Diagnostic, DiagnosticSeverity, CodeAction, CodeActionKind, CodeActionParams, TextEdit, WorkspaceEdit,
  FoldingRange, FoldingRangeKind, RenameParams, ExecuteCommandParams, AnnotatedTextEdit, TextDocumentEdit,
  OptionalVersionedTextDocumentIdentifier
} from 'vscode-languageserver/node';
import { TextDocument } from 'vscode-languageserver-textdocument';
import { execFile } from 'child_process';
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath, pathToFileURL } from 'url';
import {
  Analysis, DeclInfo, Occurrence, Span, Workspace, commentAt, declSource, tokenAt, typeNameCode,
  COMMENT, EOF, IDENT, PUNCT, STRING, Token
} from './analysis';
import { ast, cpLength } from './sfparse';
import {
  CONTAINER_TYPES, DISCRIMINATOR_MODES, ENUM_VALUE_RANGE, LIMITS, PRIMITIVE_ALIASES, PRIMITIVE_TYPES, attributeNames, attributesOf,
  canonicalPrimitive, isPrimitive, primitiveKind
} from './facts';
import { ATTRIBUTE_DOCS, CONTAINER_DOCS, DISCRIMINATOR_DOCS, KEYWORD_DOCS, attributeHover, primitiveDoc } from './docs';
import { CompileConfig, SfCompileEntry, compileInfoMarkdown, generatedFilesMarkdown } from './compileConfig';

const connection = createConnection(ProposedFeatures.all);
const documents: TextDocuments<TextDocument> = new TextDocuments(TextDocument);

export const MIGRATE_COMMAND = 'structFrameLs.migrateFile';
const LEGACY_CODE = 'sf-legacy-syntax';

// ── Settings ────────────────────────────────────────────────────────────────

let workspaceRoot = '';
let compileConfigPath = 'sf_compile.json';
/** The struct-frame command line (argv), e.g. ["struct-frame"] or ["python", "-m", "struct_frame"]. */
let compilerCommand: string[] = ['struct-frame'];
let hasConfigurationCapability = false;
let hasChangeAnnotations = false;
const compileConfig = new CompileConfig();

/** Split a command line into words (double or single quotes group words). */
export function splitCommand(command: string): string[] {
  const out: string[] = [];
  const re = /"([^"]*)"|'([^']*)'|(\S+)/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(command)) !== null) out.push(m[1] ?? m[2] ?? m[3]);
  return out;
}

function setCompilerCommand(value: unknown): void {
  if (Array.isArray(value) && value.length && value.every(v => typeof v === 'string')) compilerCommand = value as string[];
  else if (typeof value === 'string' && value.trim()) compilerCommand = splitCommand(value.trim());
}

function loadCompileConfig(): void {
  if (!workspaceRoot && !path.isAbsolute(compileConfigPath)) return;
  const file = path.isAbsolute(compileConfigPath) ? compileConfigPath : path.join(workspaceRoot, compileConfigPath);
  connection.console.log(compileConfig.load(file));
}

async function refreshConfiguration(): Promise<void> {
  if (hasConfigurationCapability) {
    const config = await connection.workspace.getConfiguration('structFrameLs');
    compileConfigPath = (config?.compileConfigPath as string) || 'sf_compile.json';
    setCompilerCommand(config?.compilerCommand);
  }
  loadCompileConfig();
}

// ── Files ───────────────────────────────────────────────────────────────────

const uriToPath = (uri: string): string => (uri.startsWith('file://') ? fileURLToPath(uri) : uri);
const pathToUri = (p: string): string => pathToFileURL(p).toString();

const diskCache = new Map<string, { mtime: number; text: string }>();

function readDisk(uri: string): string | undefined {
  const file = uriToPath(uri);
  try {
    const stat = fs.statSync(file);
    if (!stat.isFile()) return undefined;
    const hit = diskCache.get(uri);
    if (hit && hit.mtime === stat.mtimeMs) return hit.text;
    const text = fs.readFileSync(file, 'utf-8');
    diskCache.set(uri, { mtime: stat.mtimeMs, text });
    return text;
  } catch {
    return undefined;
  }
}

const workspace = new Workspace({
  read: uri => documents.get(uri)?.getText() ?? readDisk(uri),
  importCandidates: (importPath, fromUri) => {
    const fromDir = path.dirname(uriToPath(fromUri));
    const out = [pathToUri(path.resolve(fromDir, importPath))];
    if (workspaceRoot) out.push(pathToUri(path.resolve(workspaceRoot, importPath)));
    return out;
  },
  importHint: (importPath, fromUri) => {
    const dirs = [path.dirname(path.resolve(path.dirname(uriToPath(fromUri)), importPath))];
    if (workspaceRoot) dirs.push(path.dirname(path.resolve(workspaceRoot, importPath)));
    return `looked in ${[...new Set(dirs)].join(' and ')}`;
  }
});

let workspaceFiles: string[] | null = null;

/** Every .sf file in the workspace (cached until a watched file changes), plus open ones. */
function allSchemaUris(): string[] {
  if (workspaceFiles === null) {
    const found: string[] = [];
    const visit = (dir: string, depth: number): void => {
      if (depth > 12 || found.length > 5000) return;
      let entries: fs.Dirent[];
      try {
        entries = fs.readdirSync(dir, { withFileTypes: true });
      } catch {
        return;
      }
      for (const e of entries) {
        if (e.isDirectory()) {
          if (e.name.startsWith('.') || e.name === 'node_modules' || e.name === 'out') continue;
          visit(path.join(dir, e.name), depth + 1);
        } else if (e.isFile() && e.name.endsWith('.sf')) {
          found.push(pathToUri(path.join(dir, e.name)));
        }
      }
    };
    if (workspaceRoot) visit(workspaceRoot, 0);
    for (const f of compileConfig.sourceFiles()) found.push(pathToUri(f));
    workspaceFiles = [...new Set(found)];
  }
  return [...new Set([...documents.all().map(d => d.uri), ...workspaceFiles])];
}

// ── Positions ───────────────────────────────────────────────────────────────

/** UTF-16 offset of a 1-based code-point column on a line. */
function utf16Col(line: string, col: number): number {
  let units = 0;
  let cp = 1;
  for (const ch of line) {
    if (cp >= col) break;
    units += ch.length;
    cp++;
  }
  return units + Math.max(0, col - cp);
}

/** 1-based code-point column of a UTF-16 offset. */
function cpCol(line: string, character: number): number {
  let units = 0;
  let cp = 1;
  for (const ch of line) {
    if (units >= character) break;
    units += ch.length;
    cp++;
  }
  return cp + Math.max(0, character - units);
}

function spanRange(a: Analysis, span: Span): Range {
  const lineText = a.lines[span.line - 1] ?? '';
  const start = utf16Col(lineText, span.col);
  const lineLen = cpLength(lineText);
  const endCol = Math.min(span.col + span.length, Math.max(span.col + 1, lineLen + 1));
  return Range.create(span.line - 1, start, span.line - 1, utf16Col(lineText, endCol));
}

function lspToFront(a: Analysis, p: Position): { line: number; col: number } {
  return { line: p.line + 1, col: cpCol(a.lines[p.line] ?? '', p.character) };
}

function declRange(a: Analysis, d: DeclInfo): Range {
  const start = spanRange(a, d.start).start;
  const end = spanRange(a, d.end).end;
  return Range.create(start, end);
}

function locationOf(d: DeclInfo): Location | null {
  const a = workspace.get(d.uri);
  return a ? Location.create(d.uri, spanRange(a, d.nameSpan)) : null;
}

// ── Diagnostics ─────────────────────────────────────────────────────────────

interface DiagData {
  code: string;
  hint: string | null;
}

function validate(uri: string): void {
  const a = workspace.get(uri);
  if (!a) return;
  const diagnostics: Diagnostic[] = [];
  for (const d of workspace.diagnostics(uri)) {
    const range = d.line === null ? Range.create(0, 0, 0, 0)
      : spanRange(a, { line: d.line, col: d.col ?? 1, length: d.length });
    diagnostics.push({
      range,
      severity: d.severity === 'error' ? DiagnosticSeverity.Error : DiagnosticSeverity.Warning,
      code: d.code,
      source: 'struct-frame',
      message: d.hint ? `${d.message}\nhint: ${d.hint}` : d.message,
      data: { code: d.code, hint: d.hint } satisfies DiagData
    });
  }
  if (a.legacy) {
    const pkgTok = a.tokens.find(t => t.kind === IDENT && t.text === 'package');
    const span = pkgTok ? { line: pkgTok.pos.line, col: pkgTok.pos.col, length: 7 } : { line: 1, col: 1, length: 1 };
    diagnostics.push({
      range: spanRange(a, span),
      severity: DiagnosticSeverity.Information,
      code: LEGACY_CODE,
      source: 'struct-frame',
      message: 'This file uses the old proto-style syntax. Convert it with the "Migrate legacy file" quick fix (struct-frame migrate).',
      data: { code: LEGACY_CODE, hint: null } satisfies DiagData
    });
  }
  connection.sendDiagnostics({ uri, diagnostics });
}

function validateOpenDocuments(): void {
  for (const doc of documents.all()) validate(doc.uri);
}

// ── Lifecycle ───────────────────────────────────────────────────────────────

connection.onInitialize((params: InitializeParams) => {
  const caps = params.capabilities;
  hasConfigurationCapability = !!caps.workspace?.configuration;
  hasChangeAnnotations = !!caps.workspace?.workspaceEdit?.changeAnnotationSupport;
  const init = (params.initializationOptions ?? {}) as { compilerCommand?: unknown; compileConfigPath?: unknown };
  setCompilerCommand(init.compilerCommand);
  if (typeof init.compileConfigPath === 'string') compileConfigPath = init.compileConfigPath;
  if (params.workspaceFolders && params.workspaceFolders.length > 0) workspaceRoot = uriToPath(params.workspaceFolders[0].uri);
  else if (params.rootUri) workspaceRoot = uriToPath(params.rootUri);

  const result: InitializeResult = {
    capabilities: {
      textDocumentSync: TextDocumentSyncKind.Incremental,
      completionProvider: { resolveProvider: false, triggerCharacters: [' ', '[', '=', '"', '<', ',', '@', '.'] },
      definitionProvider: true,
      hoverProvider: true,
      documentSymbolProvider: true,
      codeActionProvider: { codeActionKinds: [CodeActionKind.QuickFix, CodeActionKind.Source] },
      executeCommandProvider: { commands: [MIGRATE_COMMAND] },
      foldingRangeProvider: true,
      referencesProvider: true,
      workspaceSymbolProvider: true,
      renameProvider: { prepareProvider: true }
    }
  };
  if (caps.workspace?.workspaceFolders) result.capabilities.workspace = { workspaceFolders: { supported: true } };
  return result;
});

connection.onInitialized(async () => {
  if (hasConfigurationCapability) connection.client.register(DidChangeConfigurationNotification.type, undefined);
  await refreshConfiguration();
});

connection.onDidChangeConfiguration(async () => {
  await refreshConfiguration();
  validateOpenDocuments();
});

connection.onDidChangeWatchedFiles(params => {
  for (const change of params.changes) {
    if (change.uri.endsWith('sf_compile.json')) loadCompileConfig();
    if (change.uri.endsWith('.sf')) {
      workspaceFiles = null;
      diskCache.delete(change.uri);
      workspace.forget(change.uri);
    }
  }
  validateOpenDocuments();
});

documents.onDidChangeContent(() => validateOpenDocuments());

documents.onDidClose(e => {
  workspace.forget(e.document.uri);
  connection.sendDiagnostics({ uri: e.document.uri, diagnostics: [] });
});

// ── Context at the cursor ───────────────────────────────────────────────────

function occurrenceAt(a: Analysis, p: Position): { index: number; token: Token; occ: Occurrence | undefined } | undefined {
  const { line, col } = lspToFront(a, p);
  const index = tokenAt(a, line, col);
  if (index === undefined) return undefined;
  return { index, token: a.tokens[index], occ: a.occurrences.get(index) };
}

const docText = (comments: ast.Comments): string =>
  ast.leadingDocs(comments)
    .map(t => t.replace(/^\/\/\s?/, '').replace(/^\/\*+\s?/, '').replace(/\s*\*\/$/, '').replace(/^\s*\* ?/gm, ''))
    .join('\n');

function sameDecl(x: DeclInfo | undefined, y: DeclInfo | undefined): boolean {
  return !!x && !!y && x.uri === y.uri && x.nameSpan.line === y.nameSpan.line && x.nameSpan.col === y.nameSpan.col;
}

function packageId(a: Analysis | undefined): bigint | null {
  const id = a?.file.package?.id;
  return id?.node === 'IntLit' ? id.value : null;
}

const hex = (v: bigint | number, width = 2): string => `0x${v.toString(16).toUpperCase().padStart(width, '0')}`;

function messageIdText(a: Analysis, m: ast.MessageDecl): string {
  if (m.id?.node !== 'IntLit') return '';
  const id = m.id.value;
  const pkg = packageId(a);
  const wire = pkg !== null ? (pkg << 8n) | id : id;
  return pkg !== null ? `@${id} (wire id ${hex(wire, 4)} = package ${pkg} << 8 | ${id})` : `@${id} (${hex(id, id > 255n ? 4 : 2)})`;
}

// ── Hover ───────────────────────────────────────────────────────────────────

const md = (value: string): Hover => ({ contents: { kind: MarkupKind.Markdown, value } });

function declHover(d: DeclInfo, showSource: boolean): string {
  const a = workspace.get(d.uri);
  const where = d.parent ? ` (in \`${d.parent.name}\`)` : '';
  const pkg = d.pkg ? ` — package \`${d.pkg}\`` : '';
  let head = `**${d.kind} ${d.name}**${where}${pkg}`;
  if (a && d.node.node === 'MessageDecl' && d.node.kind === 'message') head += `\n\nid ${messageIdText(a, d.node)}`;
  const docs = docText(d.node.comments);
  const entry = d.kind !== 'const' && d.kind !== 'service' ? compileConfig.find(d.name, d.pkg) : null;
  const source = showSource && a ? `\n\n\`\`\`sf\n${declSource(a, d)}\n\`\`\`` : '';
  return `${head}${docs ? `\n\n${docs}` : ''}${source}${entry ? compileInfoMarkdown(entry) + generatedFilesMarkdown(entry) : ''}`;
}

function oneofHover(a: Analysis, oneof: ast.OneofDecl, msg: ast.MessageDecl): string {
  const attr = oneof.attrs.find(x => x.name === 'discriminator');
  const value = attr?.value;
  const mode = value?.node === 'NameRef' ? value.name : value?.node === 'StrLit' ? value.value : 'auto';
  const variants = ast.oneofVariants(oneof);
  const flags = oneof.attrs.filter(x => x.name !== 'discriminator').map(x => `\`${x.name}${x.value ? ' = …' : ''}\``);
  const resolveId = (v: ast.FieldDecl): bigint | null => {
    const d = v.type.container === null ? workspace.resolveType(a.uri, v.type.name, msg) : undefined;
    return d?.node.node === 'MessageDecl' && d.node.kind === 'message' && d.node.id?.node === 'IntLit' ? d.node.id.value : null;
  };
  let effective = mode;
  if (mode === 'auto') effective = variants.length && variants.every(v => resolveId(v) !== null) ? 'msgid' : 'field_order';
  const head = `**oneof ${oneof.name}** (in \`${msg.name}\`)${flags.length ? ` — ${flags.join(', ')}` : ''}`;
  const modeText = mode === effective ? `\`${mode}\`` : `\`${mode}\` → \`${effective}\``;
  let body: string;
  if (effective === 'none') body = `discriminator: ${modeText} — none stored`;
  else if (effective === 'msgid') {
    const lines = variants.map(v => `  ${v.type.spelled || v.type.name} ${v.name};  // id ${resolveId(v) ?? '?'}`);
    body = `discriminator: ${modeText} (uint16)\n\n\`\`\`sf\noneof ${oneof.name} {\n${lines.join('\n')}\n}\n\`\`\``;
  } else {
    const lines = variants.map((v, i) => `  ${v.name.replace(/([a-z])([A-Z])/g, '$1_$2').toUpperCase()} = ${i + 1};`);
    body = `discriminator: ${modeText} (uint8)\n\nGenerated companion enum \`${msg.name}${capitalize(oneof.name)}Field\`:\n\`\`\`sf\n{\n${lines.join('\n')}\n}\n\`\`\``;
  }
  const info = compileConfig.config?.messages.find(m => m.name === msg.name)?.oneofs?.find(o => o.name === oneof.name);
  const sizes = info ? `\n\n- size: ${info.size} bytes${info.variable ? ' (variable)' : ''}` : '';
  return `${head}\n\n${body}${sizes}`;
}

const capitalize = (s: string): string => s.replace(/(^|_)([a-z])/g, (_m, _u, c: string) => c.toUpperCase());

function fieldHover(a: Analysis, f: ast.FieldDecl, msg: ast.MessageDecl, oneof: ast.OneofDecl | null): string {
  const lineText = (a.lines[f.pos.line - 1] ?? '').trim();
  const where = oneof ? `variant of oneof \`${oneof.name}\` in \`${msg.name}\`` : `field of \`${msg.name}\``;
  const notes: string[] = [];
  const t = f.type;
  if (t.container !== null) {
    const doc = CONTAINER_DOCS[t.container];
    if (doc) notes.push(doc);
  } else if (isPrimitive(canonicalPrimitive(t.name))) {
    notes.push(primitiveDoc(t.name) ?? '');
  }
  const docs = docText(f.comments);
  return `**${f.name}** *(${where})*\n\n\`\`\`sf\n${lineText}\n\`\`\`${docs ? `\n\n${docs}` : ''}${notes.length ? `\n\n${notes.join('\n\n')}` : ''}`;
}

connection.onHover((params: TextDocumentPositionParams): Hover | null => {
  const a = workspace.get(params.textDocument.uri);
  if (!a) return null;
  const hit = occurrenceAt(a, params.position);
  if (!hit) return null;
  const { token, occ, index } = hit;
  if (occ) {
    switch (occ.role) {
      case 'decl': return md(declHover(occ.decl, false));
      case 'type': {
        const t = occ.typeRef;
        if (t.container !== null) return md(`**${t.spelled}** *(${t.container === t.spelled ? 'container type' : `short name of \`${t.container}\``})*\n\n${CONTAINER_DOCS[t.container] ?? ''}`);
        const prim = primitiveDoc(t.name);
        if (prim) return md(`**${t.name}** (primitive type)\n\n${prim}`);
        const d = workspace.resolveType(a.uri, occ.name, occ.message);
        if (d) return md(declHover(d, true));
        const entry = compileConfig.find(occ.name.split('.').pop()!);
        if (entry) return md(`**${compileConfig.isEnum(entry.name) ? 'enum' : 'message'} ${entry.name}** — package \`${entry.package}\`${compileInfoMarkdown(entry)}${generatedFilesMarkdown(entry)}`);
        return null;
      }
      case 'value': {
        if (KEYWORD_DOCS[occ.name]) return md(KEYWORD_DOCS[occ.name]);
        const hitValue = workspace.resolveValue(a.uri, occ.name, occ.fieldType, occ.message);
        if (!hitValue) return null;
        if (hitValue.entry) {
          const v = hitValue.entry.value;
          return md(`**${hitValue.decl.name}.${hitValue.entry.name}**${v?.node === 'IntLit' ? ` = ${v.value}` : ''} *(enum entry)*${docText(hitValue.entry.comments) ? `\n\n${docText(hitValue.entry.comments)}` : ''}`);
        }
        return md(declHover(hitValue.decl, true));
      }
      case 'field': return md(fieldHover(a, occ.field, occ.message, occ.oneof));
      case 'oneof': return md(oneofHover(a, occ.oneof, occ.message));
      case 'entry': {
        const v = occ.entry.value;
        const val = v?.node === 'IntLit' ? v.value : null;
        const docs = docText(occ.entry.comments);
        return md(`**${occ.enumDecl.name}.${occ.entry.name}**${val !== null ? ` = ${val} (${hex(val)})` : ''} *(enum entry)*${docs ? `\n\n${docs}` : ''}\n\nEnums are stored in one byte: values ${ENUM_VALUE_RANGE.min}–${ENUM_VALUE_RANGE.max}.`);
      }
      case 'rpc': {
        const r = occ.rpc;
        return md(`**rpc ${r.name}** (in service \`${occ.service.name}\`)\n\n\`\`\`sf\n${(a.lines[r.pos.line - 1] ?? '').trim()}\n\`\`\``);
      }
      case 'attr': {
        const h = attributeHover(occ.kind, occ.attr.name);
        return h ? md(h) : null;
      }
      case 'id': return md(`**message id** of \`${occ.message.name}\`: ${messageIdText(a, occ.message)}\n\nThe low byte must be non-zero: id 0 carries struct-frame's system messages.`);
      case 'import': {
        const target = workspace.resolveImport(occ.imp.path, a.uri);
        const imported = target ? workspace.get(target) : undefined;
        if (!imported) return md(`Import \`${occ.imp.path}\` — file not found`);
        const list = imported.decls.filter(d => d.parent === null).map(d => `- **${d.kind}** \`${d.name}\``).join('\n');
        return md(`**package** \`${imported.file.package?.name ?? '?'}\` — \`${occ.imp.path}\`\n\n${list || '*No declarations*'}`);
      }
      case 'package': {
        const pkg = a.file.package!;
        const id = packageId(a);
        return md(`**package ${pkg.name}**${id !== null ? ` @${id}` : ''}${docText(pkg.comments) ? `\n\n${docText(pkg.comments)}` : ''}\n\n${KEYWORD_DOCS.package}`);
      }
    }
  }
  // Discriminator mode after `discriminator =`
  if (token.kind === IDENT && DISCRIMINATOR_MODES.includes(token.text)) {
    const prev = previousCode(a.tokens, index, 2);
    if (prev[0]?.text === '=' && prev[1]?.text === 'discriminator') {
      return md(`**${token.text}** *(discriminator mode)*\n\n${DISCRIMINATOR_DOCS[token.text]}`);
    }
  }
  if (token.kind === IDENT && KEYWORD_DOCS[token.text]) return md(KEYWORD_DOCS[token.text]);
  return null;
});

function previousCode(tokens: Token[], index: number, count: number): Token[] {
  const out: Token[] = [];
  for (let j = index - 1; j >= 0 && out.length < count; j--) if (tokens[j].kind !== COMMENT) out.push(tokens[j]);
  return out;
}

// ── Definition ──────────────────────────────────────────────────────────────

function generatedLocations(entry: SfCompileEntry | null): Location[] {
  if (!entry) return [];
  return compileConfig.generatedLocations(entry).map(g => Location.create(pathToUri(g.file), Range.create(g.line, 0, g.line, g.element.length)));
}

connection.onDefinition((params: TextDocumentPositionParams): Definition | null => {
  const a = workspace.get(params.textDocument.uri);
  if (!a) return null;
  const hit = occurrenceAt(a, params.position);
  if (!hit?.occ) return null;
  const occ = hit.occ;
  switch (occ.role) {
    case 'import': {
      const target = workspace.resolveImport(occ.imp.path, a.uri);
      return target ? Location.create(target, Range.create(0, 0, 0, 0)) : null;
    }
    case 'decl': {
      // On a declaration: its generated code.
      const locs = generatedLocations(occ.decl.kind === 'const' ? null : compileConfig.find(occ.decl.name, occ.decl.pkg));
      return locs.length === 1 ? locs[0] : locs.length ? locs : null;
    }
    case 'type': {
      const d = workspace.resolveType(a.uri, occ.name, occ.message);
      if (d) return locationOf(d);
      return null;
    }
    case 'value': {
      const v = workspace.resolveValue(a.uri, occ.name, occ.fieldType, occ.message);
      if (!v) return null;
      if (v.entry) {
        const ea = workspace.get(v.decl.uri);
        return ea ? Location.create(v.decl.uri, spanRange(ea, { line: v.entry.pos.line, col: v.entry.pos.col, length: cpLength(v.entry.name) })) : null;
      }
      return locationOf(v.decl);
    }
    case 'oneof': {
      const name = `${occ.message.name}${capitalize(occ.oneof.name)}Field`;
      const locs = generatedLocations(compileConfig.config?.enums.find(e => e.name === name || e.name === capitalize(occ.oneof.name)) ?? null);
      return locs.length === 1 ? locs[0] : locs.length ? locs : null;
    }
    default:
      return null;
  }
});

// ── References and rename ───────────────────────────────────────────────────

type Target = { decl: DeclInfo; entry?: ast.EnumEntry };

function targetAt(a: Analysis, p: Position): Target | undefined {
  const hit = occurrenceAt(a, p);
  const occ = hit?.occ;
  if (!occ) return undefined;
  if (occ.role === 'decl') return { decl: occ.decl };
  if (occ.role === 'type') {
    if (occ.segment !== occ.name.split('.').length - 1) return undefined;
    const d = workspace.resolveType(a.uri, occ.name, occ.message);
    return d ? { decl: d } : undefined;
  }
  if (occ.role === 'value') {
    const v = workspace.resolveValue(a.uri, occ.name, occ.fieldType, occ.message);
    if (!v) return undefined;
    const parts = occ.name.split('.');
    const word = parts[occ.segment];
    if (v.entry && occ.segment < parts.length - 1) return word === v.decl.name ? { decl: v.decl } : undefined;
    if (v.entry ? word !== v.entry.name : word !== v.decl.name) return undefined;
    return v;
  }
  if (occ.role === 'entry') {
    const d = a.decls.find(x => x.node === occ.enumDecl);
    return d ? { decl: d, entry: occ.entry } : undefined;
  }
  return undefined;
}

/** Every place (uri, token span) that names *target*, across the workspace. */
function referencesTo(target: Target, includeDeclaration: boolean): Array<{ uri: string; span: Span; a: Analysis }> {
  const out: Array<{ uri: string; span: Span; a: Analysis }> = [];
  const name = target.entry ? target.entry.name : target.decl.name;
  for (const uri of allSchemaUris()) {
    const a = workspace.get(uri);
    if (!a) continue;
    for (const [i, occ] of a.occurrences) {
      const tok = a.tokens[i];
      if (tok.text !== name) continue;
      let match = false;
      if (occ.role === 'decl') match = includeDeclaration && !target.entry && sameDecl(occ.decl, target.decl);
      else if (occ.role === 'entry') match = includeDeclaration && !!target.entry && occ.entry === target.entry;
      else if (occ.role === 'type' && !target.entry) match = sameDecl(workspace.resolveType(uri, occ.name, occ.message), target.decl);
      else if (occ.role === 'value') {
        const v = workspace.resolveValue(uri, occ.name, occ.fieldType, occ.message);
        const last = occ.segment === occ.name.split('.').length - 1;
        match = !!v && sameDecl(v.decl, target.decl) &&
          (target.entry ? v.entry?.name === target.entry.name && last : !v.entry || !last);
      }
      if (match) out.push({ uri, span: { line: tok.pos.line, col: tok.pos.col, length: cpLength(tok.text) }, a });
    }
  }
  return out;
}

connection.onReferences(params => {
  const a = workspace.get(params.textDocument.uri);
  if (!a) return [];
  const target = targetAt(a, params.position);
  if (!target) return [];
  return referencesTo(target, params.context.includeDeclaration).map(r => Location.create(r.uri, spanRange(r.a, r.span)));
});

connection.onPrepareRename(params => {
  const a = workspace.get(params.textDocument.uri);
  if (!a) return null;
  const target = targetAt(a, params.position);
  if (!target || target.decl.kind === 'service') return null;
  const hit = occurrenceAt(a, params.position)!;
  return spanRange(a, { line: hit.token.pos.line, col: hit.token.pos.col, length: cpLength(hit.token.text) });
});

/** Messages whose magic bytes depend on the name of *decl* (they embed it directly). */
export function embeddingMessages(decl: DeclInfo): string[] {
  if (decl.kind !== 'struct' && decl.kind !== 'message') return [];
  const out: string[] = [];
  for (const uri of allSchemaUris()) {
    const a = workspace.get(uri);
    if (!a) continue;
    for (const d of a.decls) {
      if (d.node.node !== 'MessageDecl' || d.node.kind !== 'message') continue;
      const m = d.node;
      if (m.attrs.some(x => x.name === 'magic')) continue;
      const types: ast.TypeRef[] = [];
      for (const mem of m.members) {
        if (mem.node === 'FieldDecl') types.push(mem.type);
        else if (mem.node === 'OneofDecl') types.push(...mem.variants.map(v => v.type));
      }
      const embeds = types.some(t => {
        const named = t.element ?? t;
        return named.container === null && sameDecl(workspace.resolveType(uri, named.name, m), decl);
      });
      if (embeds) out.push(d.pkg && d.pkg !== decl.pkg ? `${d.pkg}.${m.name}` : m.name);
    }
  }
  return [...new Set(out)];
}

connection.onRenameRequest((params: RenameParams): WorkspaceEdit | null => {
  const a = workspace.get(params.textDocument.uri);
  if (!a) return null;
  const target = targetAt(a, params.position);
  if (!target) return null;
  const newName = params.newName.trim();
  if (!/^[A-Za-z_][A-Za-z0-9_]*$/.test(newName)) return null;
  const refs = referencesTo(target, true);

  let warning: string | null = null;
  if (!target.entry && (target.decl.kind === 'struct' || target.decl.kind === 'message')) {
    const embedders = embeddingMessages(target.decl);
    if (embedders.length && typeNameCode(target.decl.name) !== typeNameCode(newName)) {
      warning = `Renaming ${target.decl.kind} ${target.decl.name} changes the magic bytes of ${embedders.length === 1 ? 'the message' : `${embedders.length} messages`} ` +
        `that embed${embedders.length === 1 ? 's' : ''} it (${embedders.join(', ')}): a type's name feeds the magic bytes of every message that embeds it, ` +
        'so receivers built from the old schema will reject those frames. Regenerate both sides, or pin the old values with [magic = [..]].';
      connection.window.showWarningMessage(warning);
    }
  }

  const byUri = new Map<string, TextEdit[]>();
  for (const r of refs) {
    const list = byUri.get(r.uri) ?? [];
    list.push(TextEdit.replace(spanRange(r.a, r.span), newName));
    byUri.set(r.uri, list);
  }
  if (warning && hasChangeAnnotations) {
    const annotationId = 'magic-bytes';
    return {
      documentChanges: [...byUri].map(([uri, edits]) => TextDocumentEdit.create(
        OptionalVersionedTextDocumentIdentifier.create(uri, documents.get(uri)?.version ?? null),
        edits.map(e => AnnotatedTextEdit.replace(e.range, e.newText, annotationId)))),
      changeAnnotations: {
        [annotationId]: { label: 'Changes magic bytes', description: warning, needsConfirmation: true }
      }
    };
  }
  return { changes: Object.fromEntries(byUri) };
});

// ── Completion ──────────────────────────────────────────────────────────────

type Frame = { kind: string; name?: string };

interface CursorContext {
  frame: Frame;
  parent: Frame | null;
  /** Code tokens of the current statement before the cursor (without the word being typed). */
  stmt: Token[];
  /** Innermost open bracket in the statement. */
  bracket: 'attr' | 'array' | null;
  /** Inside `<...>` of a container type. */
  angle: boolean;
  /** The statement has a top-level `=` (a value is being written). */
  inValue: boolean;
  inImportString: boolean;
  inComment: boolean;
}

function cursorContext(a: Analysis, p: Position): CursorContext {
  const { line, col } = lspToFront(a, p);
  const before = (t: Token): boolean => t.pos.line < line || (t.pos.line === line && t.pos.col < col);
  const ctx: CursorContext = {
    frame: { kind: 'top' }, parent: null, stmt: [], bracket: null, angle: false, inValue: false,
    inImportString: false, inComment: !!commentAt(a, line, col)
  };
  const frames: Frame[] = [{ kind: 'top' }];
  let stmt: Token[] = [];
  const code = a.tokens.filter(t => t.kind !== COMMENT && t.kind !== EOF && before(t));
  // The word being typed is not part of the context.
  const last = code[code.length - 1];
  if (last && last.kind === IDENT && last.pos.line === line && last.pos.col + cpLength(last.text) === col) code.pop();
  if (last && last.kind === STRING && last.pos.line === line && col <= last.pos.col + cpLength(last.text) &&
      !(last.text.length > 1 && last.text.endsWith('"') && col === last.pos.col + cpLength(last.text))) {
    const prev = code[code.length - 2];
    ctx.inImportString = prev?.text === 'import';
  }
  let valueDepth = 0;
  for (const t of code) {
    if (t.kind === PUNCT && t.text === '{') {
      const hasEq = stmt.some(x => x.text === '=');
      if (hasEq || valueDepth > 0) {
        valueDepth++;
        stmt.push(t);
        continue;
      }
      const head = stmt[0]?.text;
      const top = frames[frames.length - 1];
      let kind = 'block';
      if (head === 'message' || head === 'struct') kind = 'message';
      else if (head === 'enum') kind = 'enum';
      else if (head === 'oneof') kind = 'oneof';
      else if (head === 'service') kind = 'service';
      else if (head === 'extensions') kind = `ext-${top.kind}`;
      frames.push({ kind, name: stmt[1]?.kind === IDENT ? stmt[1].text : top.name });
      stmt = [];
      continue;
    }
    if (t.kind === PUNCT && t.text === '}') {
      if (valueDepth > 0) {
        valueDepth--;
        stmt.push(t);
        continue;
      }
      if (frames.length > 1) frames.pop();
      stmt = [];
      continue;
    }
    if (t.kind === PUNCT && t.text === ';') {
      stmt = [];
      valueDepth = 0;
      continue;
    }
    stmt.push(t);
  }
  ctx.frame = frames[frames.length - 1];
  ctx.parent = frames.length > 1 ? frames[frames.length - 2] : null;
  ctx.stmt = stmt;
  const brackets: Array<{ kind: 'attr' | 'array'; eq: boolean }> = [];
  let angle = 0;
  for (const t of stmt) {
    if (t.kind !== PUNCT) continue;
    const open = brackets[brackets.length - 1];
    if (t.text === '[') {
      const value = open ? open.kind === 'array' || open.eq : ctx.inValue;
      brackets.push({ kind: value ? 'array' : 'attr', eq: false });
    } else if (t.text === ']') brackets.pop();
    else if (t.text === ',' && open) open.eq = false;
    else if (t.text === '=') {
      if (open) open.eq = true;
      else ctx.inValue = true;
    } else if (t.text === '<') angle++;
    else if (t.text === '>') angle = Math.max(0, angle - 1);
  }
  ctx.bracket = brackets.length ? brackets[brackets.length - 1].kind : null;
  ctx.angle = angle > 0;
  return ctx;
}

function nextFreeMessageId(a: Analysis): number {
  const used = new Set<bigint>();
  for (const d of a.decls) if (d.node.node === 'MessageDecl' && d.node.id?.node === 'IntLit') used.add(d.node.id.value);
  const max = packageId(a) !== null ? LIMITS.msgidWithPkgid.max : LIMITS.msgid.max;
  for (let id = 1; id <= max; id++) if ((id & 0xff) !== 0 && !used.has(BigInt(id))) return id;
  return 1;
}

function typeCompletions(a: Analysis, messageName: string | undefined, elementsOnly = false): CompletionItem[] {
  const items: CompletionItem[] = [];
  for (const t of PRIMITIVE_TYPES) {
    if (t === 'string' || t === 'bytes') continue;
    items.push({ label: t, kind: CompletionItemKind.Keyword, detail: 'primitive', documentation: primitiveDoc(t), sortText: `1${t}` });
  }
  for (const [alias, long] of Object.entries(PRIMITIVE_ALIASES)) {
    items.push({ label: alias, kind: CompletionItemKind.Keyword, detail: `primitive (short name of ${long})`, sortText: `2${alias}` });
  }
  for (const [spelling, info] of Object.entries(CONTAINER_TYPES)) {
    if (elementsOnly && info.sizing === 'bounded' && info.element !== 'elements') continue;
    if (elementsOnly && info.element === 'elements') continue;
    const snippet = info.element === 'elements' ? `${spelling}<\${1:uint8}, \${2:N}>` : `${spelling}<\${1:N}>`;
    items.push({
      label: `${spelling}<${info.element === 'elements' ? 'T, N' : 'N'}>`, filterText: spelling, kind: CompletionItemKind.Struct,
      insertText: snippet, insertTextFormat: InsertTextFormat.Snippet, detail: info.canonical === spelling ? 'container' : `container (${info.canonical})`,
      documentation: CONTAINER_DOCS[info.canonical], sortText: `3${spelling}`
    });
  }
  const own = a.file.package?.name;
  const seen = new Set<string>();
  for (const d of workspace.visibleDecls(a.uri)) {
    if (d.kind === 'const' || d.kind === 'service') continue;
    if (d.parent && d.parent.name !== messageName) continue;
    if (d.parent && d.uri !== a.uri) continue;
    const label = d.pkg !== own && d.parent === null && workspace.visibleDecls(a.uri).some(x => x !== d && x.name === d.name && x.parent === null) ? `${d.pkg}.${d.name}` : d.name;
    if (seen.has(label)) continue;
    seen.add(label);
    items.push({
      label, kind: d.kind === 'enum' ? CompletionItemKind.Enum : d.kind === 'struct' ? CompletionItemKind.Struct : CompletionItemKind.Class,
      detail: `${d.kind}${d.pkg !== own ? ` (${d.pkg})` : ''}`, sortText: `0${label}`
    });
  }
  for (const e of compileConfig.all()) {
    if (seen.has(e.name) || e.parent_message) continue;
    seen.add(e.name);
    items.push({ label: e.name, kind: compileConfig.isEnum(e.name) ? CompletionItemKind.Enum : CompletionItemKind.Class, detail: `from sf_compile.json (${e.package}); import its file`, sortText: `4${e.name}` });
  }
  return items;
}

function constCompletions(a: Analysis, kinds?: string[]): CompletionItem[] {
  const own = a.file.package?.name;
  return workspace.visibleDecls(a.uri)
    .filter(d => d.kind === 'const')
    .filter(d => {
      if (!kinds) return true;
      const node = d.node as ast.ConstDecl;
      return kinds.includes(primitiveKind(canonicalPrimitive(node.type.name)) ?? '');
    })
    .map(d => ({ label: d.pkg === own ? d.name : `${d.pkg}.${d.name}`, kind: CompletionItemKind.Constant, detail: `const (${d.pkg})` }));
}

function importPathCompletions(a: Analysis): CompletionItem[] {
  const file = uriToPath(a.uri);
  const dir = path.dirname(file);
  const items: CompletionItem[] = [];
  const scan = (d: string, prefix: string, depth: number): void => {
    if (depth > 4) return;
    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(d, { withFileTypes: true });
    } catch {
      return;
    }
    for (const e of entries) {
      if (e.isDirectory() && !e.name.startsWith('.') && e.name !== 'node_modules') scan(path.join(d, e.name), `${prefix}${e.name}/`, depth + 1);
      else if (e.isFile() && e.name.endsWith('.sf') && path.join(d, e.name) !== file) {
        items.push({ label: `${prefix}${e.name}`, kind: CompletionItemKind.File, detail: '.sf import' });
      }
    }
  };
  scan(dir, '', 0);
  return items;
}

const snippet = (label: string, body: string, detail: string, sort = '0'): CompletionItem => ({
  label, kind: CompletionItemKind.Snippet, insertText: body, insertTextFormat: InsertTextFormat.Snippet, detail, sortText: `${sort}${label}`,
  documentation: KEYWORD_DOCS[label] ? { kind: MarkupKind.Markdown, value: KEYWORD_DOCS[label] } : undefined
});

function attributeKindFor(ctx: CursorContext): string {
  const head = ctx.stmt[0]?.text;
  if (ctx.frame.kind === 'service' || head === 'rpc') return 'rpc';
  if (head === 'message' || head === 'struct' || head === 'oneof' || head === 'enum') return head;
  return 'field';
}

connection.onCompletion((params: TextDocumentPositionParams): CompletionItem[] => {
  const a = workspace.get(params.textDocument.uri);
  if (!a) return [];
  const ctx = cursorContext(a, params.position);
  if (ctx.inComment) return [];
  if (ctx.inImportString) return importPathCompletions(a);
  const stmt = ctx.stmt;
  const last = stmt[stmt.length - 1];

  // [attributes]
  if (ctx.bracket === 'attr') {
    const kind = attributeKindFor(ctx);
    const allowed = attributesOf(kind);
    if (last?.text === '=') {
      const name = stmt[stmt.length - 2]?.text ?? '';
      const vtype = allowed[name];
      if (vtype === 'discriminator') {
        return DISCRIMINATOR_MODES.map(m => ({ label: m, kind: CompletionItemKind.EnumMember, documentation: DISCRIMINATOR_DOCS[m] }));
      }
      if (vtype === 'bool') return ['true', 'false'].map(v => ({ label: v, kind: CompletionItemKind.Keyword }));
      if (vtype === 'magic') return [snippet('[0xA3, 0x7F]', '[0x${1:A3}, 0x${2:7F}]', 'two magic bytes')];
      if (vtype === 'int') return constCompletions(a, ['int']);
      return [];
    }
    if (last?.text === '[' || last?.text === ',') {
      const given = new Set(stmt.filter((t, i) => t.kind === IDENT && (stmt[i - 1]?.text === '[' || stmt[i - 1]?.text === ',')).map(t => t.text));
      return attributeNames(kind).filter(n => !given.has(n)).map(n => ({
        label: n, kind: CompletionItemKind.Property, detail: `${kind} attribute (${allowed[n]})`,
        documentation: ATTRIBUTE_DOCS[kind]?.[n] ? { kind: MarkupKind.Markdown, value: ATTRIBUTE_DOCS[kind][n] } : undefined,
        ...(allowed[n] === 'bool' ? {} : { insertText: `${n} = `, command: { title: 'values', command: 'editor.action.triggerSuggest' } })
      }));
    }
    return [];
  }

  // container type parameters
  if (ctx.angle) {
    const open = [...stmt].reverse().findIndex(t => t.text === '<');
    const containerTok = open >= 0 ? stmt[stmt.length - 2 - open] : undefined;
    const info = containerTok ? CONTAINER_TYPES[containerTok.text] : undefined;
    if (last?.text === '<' && info?.element === 'elements') return typeCompletions(a, ctx.frame.name, true);
    if (last?.text === '<' || last?.text === ',') return constCompletions(a, ['int']);
    return [];
  }

  if (last?.text === '@' && (stmt[0]?.text === 'message')) {
    const id = nextFreeMessageId(a);
    return [{ label: String(id), kind: CompletionItemKind.Value, detail: 'next free message id' }];
  }

  // values: defaults and constants
  if (ctx.inValue || ctx.bracket === 'array') {
    if (last?.text !== '=' && last?.text !== '[' && last?.text !== ',' && last?.text !== '-' && last?.text !== ':') return [];
    const items: CompletionItem[] = [];
    const typeTok = stmt[0]?.text === 'const' ? stmt[1] : stmt[0];
    let typeName = typeTok?.text ?? '';
    if (stmt[1]?.text === '.' && stmt[2]) typeName = `${typeName}.${stmt[2].text}`;
    const prim = canonicalPrimitive(typeName);
    const kind = primitiveKind(prim);
    if (kind === 'bool') items.push(...['true', 'false'].map(v => ({ label: v, kind: CompletionItemKind.Keyword })));
    if (kind === 'float') items.push(...['inf', 'nan'].map(v => ({ label: v, kind: CompletionItemKind.Keyword })));
    if (kind) items.push(...constCompletions(a, kind === 'float' ? ['int', 'float'] : [kind]));
    else if (!CONTAINER_TYPES[typeName]) {
      const d = workspace.resolveType(a.uri, typeName, a.decls.find(x => x.name === ctx.frame.name && x.node.node === 'MessageDecl')?.node as ast.MessageDecl ?? null);
      if (d?.node.node === 'EnumDecl') {
        for (const e of [...d.node.entries, ...(d.node.ext_entries ?? [])]) {
          items.push({ label: e.name, kind: CompletionItemKind.EnumMember, detail: `${d.name}${e.value?.node === 'IntLit' ? ` = ${e.value.value}` : ''}` });
        }
      }
    } else items.push(...constCompletions(a));
    return items;
  }

  // rpc request / response types
  if (stmt[0]?.text === 'rpc' && (last?.text === '(' || last?.text === '->')) {
    return workspace.visibleDecls(a.uri).filter(d => d.kind === 'message').map(d => ({ label: d.name, kind: CompletionItemKind.Class, detail: 'message' }));
  }

  if (stmt.length) return [];

  switch (ctx.frame.kind) {
    case 'top': {
      const id = nextFreeMessageId(a);
      const items = [
        snippet('message', `message \${1:Name} @\${2:${id}} {\n\t$0\n}`, 'message with an id'),
        snippet('struct', 'struct ${1:Name} {\n\t$0\n}', 'struct (embedded only)'),
        snippet('enum', 'enum ${1:Name} {\n\t${2:NONE} = 0;\n}', 'enumeration'),
        snippet('const', 'const ${1:uint8} ${2:NAME} = ${3:0};', 'constant'),
        snippet('service', 'service ${1:Name} {\n\trpc ${2:call}(${3:Request}) -> ${4:Response};\n}', 'service')
      ];
      if (!a.file.package) items.unshift(snippet('package', 'package ${1:name};', 'package declaration'));
      if (!a.file.decls.length) items.push(snippet('import', 'import "${1:file.sf}";', 'import another schema'));
      return items;
    }
    case 'message':
    case 'ext-message':
    case 'oneof':
    case 'ext-oneof': {
      const items = typeCompletions(a, ctx.frame.name);
      if (ctx.frame.kind === 'message') {
        items.push(
          snippet('oneof', 'oneof ${1:name} {\n\t$0\n}', 'union of variants', '5'),
          snippet('enum', 'enum ${1:Name} {\n\t${2:NONE} = 0;\n}', 'nested enumeration', '5'),
          snippet('extensions', 'extensions {\n\t$0\n}', 'fields added in a later revision', '5'));
      }
      if (ctx.frame.kind === 'oneof') items.push(snippet('extensions', 'extensions {\n\t$0\n}', 'variants added in a later revision', '5'));
      return items;
    }
    case 'enum':
    case 'ext-enum': {
      const decl = a.decls.find(d => d.node.node === 'EnumDecl' && d.name === ctx.frame.name)?.node as ast.EnumDecl | undefined;
      const values = decl ? [...decl.entries, ...(decl.ext_entries ?? [])].map(e => (e.value?.node === 'IntLit' ? Number(e.value.value) : -1)) : [];
      const next = values.length ? Math.max(...values) + 1 : 0;
      const items = [snippet('entry', `\${1:NAME} = \${2:${next}};`, `next value ${next}`)];
      if (ctx.frame.kind === 'enum') items.push(snippet('extensions', 'extensions {\n\t$0\n}', 'entries added in a later revision', '5'));
      return items;
    }
    case 'service':
      return [snippet('rpc', 'rpc ${1:name}(${2:Request}) -> ${3:Response};', 'call')];
    default:
      return [];
  }
});

// ── Symbols and folding ─────────────────────────────────────────────────────

function fieldSymbol(a: Analysis, f: ast.FieldDecl): DocumentSymbol {
  const range = spanRange(a, { line: f.pos.line, col: f.pos.col, length: cpLength((a.lines[f.pos.line - 1] ?? '').substring(f.pos.col - 1)) });
  return {
    name: f.name, detail: f.type.container ? f.type.spelled + '<…>' : f.type.name, kind: SymbolKind.Field, range,
    selectionRange: spanRange(a, { line: f.name_pos.line, col: f.name_pos.col, length: cpLength(f.name) })
  };
}

function declSymbol(a: Analysis, d: DeclInfo): DocumentSymbol {
  const range = declRange(a, d);
  const sel = spanRange(a, d.nameSpan);
  const fix = (s: DocumentSymbol): DocumentSymbol => {
    // The selection must lie inside the range.
    if (s.selectionRange.start.line < s.range.start.line) s.range = Range.create(s.selectionRange.start, s.range.end);
    return s;
  };
  const sym: DocumentSymbol = { name: d.name, kind: SymbolKind.Class, range, selectionRange: sel, children: [] };
  const node = d.node;
  if (node.node === 'MessageDecl') {
    sym.kind = node.kind === 'struct' ? SymbolKind.Struct : SymbolKind.Class;
    sym.detail = node.kind === 'message' && node.id?.node === 'IntLit' ? `@${node.id.value}` : node.kind;
    for (const m of node.members) {
      if (m.node === 'FieldDecl') sym.children!.push(fieldSymbol(a, m));
      else if (m.node === 'ExtensionsBlock') for (const f of m.fields) { if (f.node === 'FieldDecl') sym.children!.push({ ...fieldSymbol(a, f), detail: `${fieldSymbol(a, f).detail} (extension)` }); }
      else if (m.node === 'OneofDecl') {
        const variants = ast.oneofVariants(m).map(v => fieldSymbol(a, v));
        const first = spanRange(a, { line: m.pos.line, col: m.pos.col, length: 5 });
        const lastV = variants[variants.length - 1];
        sym.children!.push({
          name: m.name, detail: 'oneof', kind: SymbolKind.Namespace,
          range: Range.create(first.start, lastV ? lastV.range.end : first.end), selectionRange: first, children: variants
        });
      } else if (m.node === 'EnumDecl') {
        const nested = a.decls.find(x => x.node === m);
        if (nested) sym.children!.push(declSymbol(a, nested));
      }
    }
  } else if (node.node === 'EnumDecl') {
    sym.kind = SymbolKind.Enum;
    sym.children = [...node.entries, ...(node.ext_entries ?? [])].map(e => {
      const r = spanRange(a, { line: e.pos.line, col: e.pos.col, length: cpLength(e.name) });
      return { name: e.name, detail: e.value?.node === 'IntLit' ? `= ${e.value.value}` : '', kind: SymbolKind.EnumMember, range: r, selectionRange: r };
    });
  } else if (node.node === 'ConstDecl') {
    sym.kind = SymbolKind.Constant;
    sym.detail = node.type.spelled;
  } else if (node.node === 'ServiceDecl') {
    sym.kind = SymbolKind.Interface;
    sym.children = node.rpcs.map(r => {
      const rr = spanRange(a, { line: r.pos.line, col: r.pos.col, length: 3 });
      return { name: r.name, kind: SymbolKind.Method, detail: `(${r.request.name})${r.response ? ` -> ${r.response.name}` : ''}`, range: rr, selectionRange: rr };
    });
  }
  return fix(sym);
}

connection.onDocumentSymbol((params): DocumentSymbol[] => {
  const a = workspace.get(params.textDocument.uri);
  if (!a) return [];
  return a.decls.filter(d => d.parent === null).map(d => declSymbol(a, d));
});

connection.onFoldingRanges(params => {
  const a = workspace.get(params.textDocument.uri);
  if (!a) return [];
  const ranges: FoldingRange[] = [];
  const open: Token[] = [];
  for (const t of a.tokens) {
    if (t.kind === COMMENT && t.end_line > t.pos.line) {
      ranges.push(FoldingRange.create(t.pos.line - 1, t.end_line - 1, undefined, undefined, FoldingRangeKind.Comment));
    }
    if (t.kind !== PUNCT) continue;
    if (t.text === '{') open.push(t);
    else if (t.text === '}') {
      const start = open.pop();
      if (start && t.pos.line > start.pos.line) ranges.push(FoldingRange.create(start.pos.line - 1, t.pos.line - 1, undefined, undefined, FoldingRangeKind.Region));
    }
  }
  return ranges;
});

connection.onWorkspaceSymbol(params => {
  const query = params.query.toLowerCase();
  const out: SymbolInformation[] = [];
  for (const uri of allSchemaUris()) {
    const a = workspace.get(uri);
    if (!a) continue;
    for (const d of a.decls) {
      if (query && !d.name.toLowerCase().includes(query)) continue;
      const kind = d.kind === 'enum' ? SymbolKind.Enum : d.kind === 'const' ? SymbolKind.Constant : d.kind === 'struct' ? SymbolKind.Struct
        : d.kind === 'service' ? SymbolKind.Interface : SymbolKind.Class;
      out.push({ name: d.name, kind, location: Location.create(uri, declRange(a, d)), containerName: d.parent?.name ?? (d.pkg || undefined) });
    }
  }
  return out;
});

// ── Code actions ────────────────────────────────────────────────────────────

function migrateAction(uri: string, diagnostics: Diagnostic[] | undefined, kind: string): CodeAction {
  return {
    title: 'Migrate legacy file to the struct-frame language (struct-frame migrate)',
    kind,
    diagnostics,
    isPreferred: kind === CodeActionKind.QuickFix,
    command: { title: 'Migrate legacy file', command: MIGRATE_COMMAND, arguments: [uri] }
  };
}

// LSP 3.18 lets a diagnostic's message be MarkupContent; struct-frame's own are plain strings.
const diagMessage = (d: Diagnostic): string => typeof d.message === 'string' ? d.message : d.message.value;

connection.onCodeAction((params: CodeActionParams): CodeAction[] => {
  const uri = params.textDocument.uri;
  const a = workspace.get(uri);
  if (!a) return [];
  const actions: CodeAction[] = [];
  const only = params.context.only;
  const wants = (kind: string): boolean => !only || only.some(k => kind === k || kind.startsWith(`${k}.`));
  const legacyDiags = params.context.diagnostics.filter(d => d.source === 'struct-frame' &&
    (d.code === LEGACY_CODE || d.code === 'SF0301' || (d.code === 'SF0307' && /migrate/.test(diagMessage(d)))));
  if (a.legacy && wants(CodeActionKind.QuickFix) && legacyDiags.length) actions.push(migrateAction(uri, legacyDiags, CodeActionKind.QuickFix));
  if (a.legacy && wants(CodeActionKind.Source) && (only || !legacyDiags.length)) actions.push(migrateAction(uri, undefined, `${CodeActionKind.Source}.migrate`));

  for (const diag of params.context.diagnostics) {
    if (diag.source !== 'struct-frame' || !wants(CodeActionKind.QuickFix)) continue;
    const data = diag.data as DiagData | undefined;
    const message = diagMessage(diag);
    const text = `${message} ${data?.hint ?? ''}`;
    const suggestion = /did you mean '([^']+)'/.exec(text);
    if (suggestion) {
      actions.push({ title: `Change to '${suggestion[1]}'`, kind: CodeActionKind.QuickFix, diagnostics: [diag], isPreferred: true,
        edit: { changes: { [uri]: [TextEdit.replace(diag.range, suggestion[1])] } } });
    }
    if (diag.code === 'SF0307' && /needs an id/.test(message)) {
      const id = nextFreeMessageId(a);
      actions.push({ title: `Add message id @${id}`, kind: CodeActionKind.QuickFix, diagnostics: [diag],
        edit: { changes: { [uri]: [TextEdit.insert(diag.range.end, ` @${id}`)] } } });
    }
    if (diag.code === 'SF0320' && /needs a capacity/.test(message)) {
      const word = /'(\w+)'/.exec(message)?.[1] ?? 'string';
      for (const fix of [`${word}<16>`, `fixed_${word}<16>`]) {
        actions.push({ title: `Change to ${fix}`, kind: CodeActionKind.QuickFix, diagnostics: [diag],
          edit: { changes: { [uri]: [TextEdit.replace(diag.range, fix)] } } });
      }
    }
    if (diag.code === 'SF0202') {
      actions.push({ title: "Insert ';'", kind: CodeActionKind.QuickFix, diagnostics: [diag], isPreferred: true,
        edit: { changes: { [uri]: [TextEdit.insert(diag.range.start, ';')] } } });
    }
  }
  return actions;
});

/** Run `struct-frame migrate -` on *text*; resolves with the converted text. */
export function runMigrate(command: string[], text: string, cwd: string): Promise<{ text: string; warnings: string }> {
  return new Promise((resolve, reject) => {
    const [exe, ...args] = command;
    const child = execFile(exe, [...args, 'migrate', '-'], { cwd, maxBuffer: 64 * 1024 * 1024, windowsHide: true }, (err, stdout, stderr) => {
      if (err) {
        const detail = (stderr || '').trim() || err.message;
        reject(new Error(detail));
        return;
      }
      resolve({ text: stdout, warnings: (stderr || '').trim() });
    });
    child.stdin?.end(text, 'utf8');
  });
}

connection.onExecuteCommand(async (params: ExecuteCommandParams) => {
  if (params.command !== MIGRATE_COMMAND) return null;
  const uri = String(params.arguments?.[0] ?? '');
  const doc = documents.get(uri);
  const text = doc?.getText() ?? readDisk(uri);
  if (text === undefined) {
    connection.window.showErrorMessage(`Struct Frame: cannot read ${uri}`);
    return { ok: false };
  }
  const cwd = uri.startsWith('file://') ? path.dirname(uriToPath(uri)) : workspaceRoot || process.cwd();
  try {
    const result = await runMigrate(compilerCommand, text, cwd);
    const lines = text.split('\n');
    const end = Position.create(lines.length - 1, lines[lines.length - 1].length);
    const applied = await connection.workspace.applyEdit({
      label: 'Migrate legacy file',
      edit: { changes: { [uri]: [TextEdit.replace(Range.create(Position.create(0, 0), end), result.text)] } }
    });
    if (result.warnings) connection.window.showWarningMessage(`struct-frame migrate: ${result.warnings}`);
    return { ok: applied.applied };
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    connection.window.showErrorMessage(`Struct Frame: '${compilerCommand.join(' ')} migrate' failed: ${message}. ` +
      'Set structFrameLs.compilerCommand to your struct-frame command (migrate needs: pip install "struct-frame[migrate]").');
    return { ok: false, error: message };
  }
});

documents.listen(connection);
connection.listen();
