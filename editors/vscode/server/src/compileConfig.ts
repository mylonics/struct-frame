// sf_compile.json: what the compiler generated for each message and enum (written by
// `struct-frame --compile-config`). The language server uses it for hover details
// (sizes, magic bytes) and to jump to generated code.
import * as fs from 'fs';
import * as path from 'path';

export interface SfCompileGeneratedFileEntry {
  path: string;
  namespace: string | null;
  element: string;
  qualified_element: string;
}

export interface SfCompileOneofEntry {
  name: string;
  size: number;
  base_size?: number;
  variable?: boolean;
  auto_discriminator?: boolean;
  discriminator_type?: string | null;
  min_size_override?: number | null;
  max_size_override?: number | null;
  variants?: Array<{ disc_val: number; field_name: string; field_size: number }>;
}

export interface SfCompileEntry {
  name: string;
  package: string;
  source_file: string;
  generated_files: Record<string, SfCompileGeneratedFileEntry>;
  parent_message?: string;
  msgid?: number | null;
  max_size?: number;
  base_size?: number;
  min_size?: number;
  is_variable?: boolean;
  is_envelope?: boolean;
  extensions_start?: number | null;
  magic_bytes?: [number, number] | null;
  oneofs?: SfCompileOneofEntry[] | null;
}

export interface SfCompileConfig {
  messages: SfCompileEntry[];
  nested_messages?: SfCompileEntry[];
  enums: SfCompileEntry[];
}

type RawGeneratedFile = string | Partial<SfCompileGeneratedFileEntry> | null | undefined;

function normalizeGeneratedFileEntry(raw: RawGeneratedFile, fallbackElement: string): SfCompileGeneratedFileEntry | undefined {
  if (typeof raw === 'string') {
    return { path: raw, namespace: null, element: fallbackElement, qualified_element: fallbackElement };
  }
  if (!raw || typeof raw.path !== 'string') return undefined;
  return {
    path: raw.path,
    namespace: typeof raw.namespace === 'string' ? raw.namespace : null,
    element: typeof raw.element === 'string' ? raw.element : fallbackElement,
    qualified_element: typeof raw.qualified_element === 'string' ? raw.qualified_element : fallbackElement
  };
}

function normalizeEntry(raw: unknown): SfCompileEntry | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const entry = raw as Partial<SfCompileEntry> & { generated_files?: unknown };
  if (typeof entry.name !== 'string') return undefined;
  const generatedFiles: Record<string, SfCompileGeneratedFileEntry> = {};
  if (entry.generated_files && typeof entry.generated_files === 'object') {
    for (const [language, generatedFile] of Object.entries(entry.generated_files as Record<string, RawGeneratedFile>)) {
      const normalized = normalizeGeneratedFileEntry(generatedFile, entry.name);
      if (normalized) generatedFiles[language] = normalized;
    }
  }
  return {
    name: entry.name,
    package: typeof entry.package === 'string' ? entry.package : '',
    source_file: typeof entry.source_file === 'string' ? entry.source_file : '',
    generated_files: generatedFiles,
    ...(typeof entry.parent_message === 'string' ? { parent_message: entry.parent_message } : {}),
    ...(typeof entry.msgid === 'number' || entry.msgid === null ? { msgid: entry.msgid } : {}),
    ...(typeof entry.max_size === 'number' ? { max_size: entry.max_size } : {}),
    ...(typeof entry.base_size === 'number' ? { base_size: entry.base_size } : {}),
    ...(typeof entry.min_size === 'number' ? { min_size: entry.min_size } : {}),
    ...(typeof entry.is_variable === 'boolean' ? { is_variable: entry.is_variable } : {}),
    ...(typeof entry.is_envelope === 'boolean' ? { is_envelope: entry.is_envelope } : {}),
    ...(typeof entry.extensions_start === 'number' || entry.extensions_start === null ? { extensions_start: entry.extensions_start } : {}),
    ...(Array.isArray(entry.magic_bytes) ? { magic_bytes: entry.magic_bytes as [number, number] } : {}),
    ...(Array.isArray(entry.oneofs) ? { oneofs: entry.oneofs } : {})
  };
}

export function normalizeSfCompileConfig(raw: unknown): SfCompileConfig {
  if (!raw || typeof raw !== 'object') return { messages: [], nested_messages: [], enums: [] };
  const config = raw as { messages?: unknown; nested_messages?: unknown; enums?: unknown };
  const entries = (list: unknown): SfCompileEntry[] =>
    Array.isArray(list) ? list.map(normalizeEntry).filter((e): e is SfCompileEntry => e !== undefined) : [];
  return { messages: entries(config.messages), nested_messages: entries(config.nested_messages), enums: entries(config.enums) };
}

export class CompileConfig {
  config: SfCompileConfig | null = null;
  /** Absolute path of the loaded file. */
  file = '';

  load(configPath: string): string {
    this.file = configPath;
    try {
      this.config = normalizeSfCompileConfig(JSON.parse(fs.readFileSync(configPath, 'utf-8')));
      const msgs = this.config.messages.length + (this.config.nested_messages?.length ?? 0);
      return `loaded ${msgs} message(s) and ${this.config.enums.length} enum(s) from '${configPath}'`;
    } catch (err) {
      this.config = null;
      return `no compile config at '${configPath}' (${err instanceof Error ? err.message : err})`;
    }
  }

  get dir(): string {
    return this.file ? path.dirname(this.file) : '';
  }

  all(): SfCompileEntry[] {
    if (!this.config) return [];
    return [...this.config.messages, ...(this.config.nested_messages ?? []), ...this.config.enums];
  }

  find(name: string, pkg?: string): SfCompileEntry | null {
    const hits = this.all().filter(e => e.name === name);
    return hits.find(e => pkg === undefined || e.package === pkg) ?? hits[0] ?? null;
  }

  isEnum(name: string): boolean {
    return !!this.config?.enums.some(e => e.name === name);
  }

  /** Absolute paths of the schema files the config was generated from. */
  sourceFiles(): string[] {
    const out = new Set<string>();
    for (const e of this.all()) if (e.source_file) out.add(path.resolve(this.dir, e.source_file));
    return [...out];
  }

  /** Locations of an element in the generated files: [absolute path, line, element]. */
  generatedLocations(entry: SfCompileEntry): Array<{ file: string; line: number; element: string }> {
    const out: Array<{ file: string; line: number; element: string }> = [];
    const seen = new Set<string>();
    for (const f of Object.values(entry.generated_files)) {
      if (!f?.path) continue;
      const abs = path.resolve(this.dir, f.path);
      if (seen.has(abs)) continue;
      seen.add(abs);
      try {
        if (!fs.statSync(abs).isFile()) continue;
      } catch {
        continue;
      }
      out.push({ file: abs, line: findElementLine(abs, f.element), element: f.element });
    }
    return out;
  }
}

function findElementLine(filePath: string, elementName: string): number {
  try {
    const lines = fs.readFileSync(filePath, 'utf-8').split('\n');
    const unqualified = elementName.includes('::') ? elementName.substring(elementName.lastIndexOf('::') + 2) : elementName;
    const escaped = unqualified.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const defRe = new RegExp(`\\b(?:struct|class|enum(?:\\s+class)?|typedef|using)\\s+${escaped}\\b`);
    const defIdx = lines.findIndex(l => defRe.test(l));
    if (defIdx >= 0) return defIdx;
    const re = new RegExp(`\\b${escaped}\\b`);
    const idx = lines.findIndex(l => re.test(l));
    return idx >= 0 ? idx : 0;
  } catch {
    return 0;
  }
}

export function compileInfoMarkdown(entry: SfCompileEntry): string {
  const hex = (b: number): string => `0x${b.toString(16).toUpperCase().padStart(2, '0')}`;
  const lines: string[] = [];
  if (entry.magic_bytes) lines.push(`**Magic bytes (checksum seed):** \`${hex(entry.magic_bytes[0])}, ${hex(entry.magic_bytes[1])}\``);
  if (entry.max_size !== undefined) {
    if (entry.is_variable) lines.push(`**Size:** ${entry.min_size ?? '?'}–${entry.max_size} bytes (variable)`);
    else if (entry.base_size !== undefined && entry.base_size !== entry.max_size) {
      lines.push(`**Size:** ${entry.base_size} bytes (base), ${entry.max_size} bytes (with extensions)`);
    } else lines.push(`**Size:** ${entry.max_size} bytes`);
  }
  return lines.length ? `\n\n${lines.join('\n\n')}` : '';
}

export function generatedFilesMarkdown(entry: SfCompileEntry): string {
  const lines = Object.entries(entry.generated_files).filter(([, v]) => v).map(([lang, info]) => {
    const detail = info.namespace ? `\`${info.element}\` (ns: \`${info.namespace}\`)` : `\`${info.element}\``;
    return `- **${lang}**: \`${info.path}\` — ${detail}`;
  });
  if (!lines.length) return '';
  const args = encodeURIComponent(JSON.stringify([{ name: entry.name }]));
  return `\n\n---\n**Generated files** (source: \`${entry.source_file}\`) — [Peek generated files](command:structFrameLs.showGeneratedFiles?${args})\n${lines.join('\n')}`;
}
