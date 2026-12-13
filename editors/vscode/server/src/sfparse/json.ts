// The syntax tree and diagnostics as the plain JSON data that
// tests/schema_corpus/generate.py writes (`.ast.json` / `.diag.json`).
import { Diagnostic } from './diagnostics';
import { Token } from './lexer';

function tokenJson(t: Token): unknown {
  return { text: t.text, pos: { line: t.pos.line, col: t.pos.col }, doc: t.doc, inline: t.inline, end_line: t.end_line, ir_text: t.ir_text };
}

function floatJson(v: number): unknown {
  if (Number.isNaN(v)) return 'nan';
  if (v === Infinity) return 'inf';
  if (v === -Infinity) return '-inf';
  return v;
}

export function astToJson(value: unknown, parent?: string, key?: string): unknown {
  if (value === null || value === undefined) return null;
  if (typeof value === 'bigint') return value.toString();
  if (typeof value === 'number') return parent === 'FloatLit' && key === 'value' ? floatJson(value) : value;
  if (typeof value === 'string' || typeof value === 'boolean') return value;
  if (Array.isArray(value)) return value.map(v => astToJson(v, parent, key));
  const obj = value as Record<string, unknown>;
  if (obj.kind === 'comment' && typeof obj.text === 'string') return tokenJson(obj as unknown as Token);
  const out: Record<string, unknown> = {};
  const node = typeof obj.node === 'string' ? obj.node : undefined;
  for (const [k, v] of Object.entries(obj)) {
    if (v === undefined) continue;
    out[k] = astToJson(v, node, k);
  }
  return out;
}

export function diagnosticToJson(d: Diagnostic, stage: 'parse' | 'lower'): unknown {
  return { stage, code: d.code, severity: d.severity, message: d.message, line: d.line, col: d.col, length: d.length, hint: d.hint };
}
