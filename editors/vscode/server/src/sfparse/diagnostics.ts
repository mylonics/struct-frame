// Diagnostics of the struct-frame schema language: a port of
// src/struct_frame/schema/diagnostics.py. Codes, messages, positions and lengths are
// identical to the Python front end (checked by __tests__/sfparse.test.ts against
// tests/schema_corpus).
//
// Positions are 1-based lines and columns. Columns and lengths count Unicode code
// points, as Python does; the language server converts them to UTF-16 offsets.

export const ERROR = 'error';
export const WARNING = 'warning';
export type Severity = typeof ERROR | typeof WARNING;

export interface Position {
  line: number;
  col: number;
}

export function pos(line: number, col: number): Position {
  return { line, col };
}

export interface Diagnostic {
  code: string;
  severity: Severity;
  message: string;
  line: number | null;
  col: number | null;
  length: number;
  hint: string | null;
}

export class DiagnosticSink {
  readonly diagnostics: Diagnostic[] = [];

  add(severity: Severity, code: string, message: string, at?: Position | null, length = 1, hint: string | null = null): Diagnostic {
    const diag: Diagnostic = {
      code, severity, message,
      line: at ? at.line : null,
      col: at ? at.col : null,
      length,
      hint: hint === undefined ? null : hint
    };
    this.diagnostics.push(diag);
    return diag;
  }

  error(code: string, message: string, at?: Position | null, length = 1, hint: string | null = null): Diagnostic {
    return this.add(ERROR, code, message, at, length, hint);
  }

  warning(code: string, message: string, at?: Position | null, length = 1, hint: string | null = null): Diagnostic {
    return this.add(WARNING, code, message, at, length, hint);
  }

  get errors(): Diagnostic[] {
    return this.diagnostics.filter(d => d.severity === ERROR);
  }
}

// ── difflib.get_close_matches (n=1, cutoff=0.6), as Python computes it ────────

function matchingCharacters(a: string[], b: string[]): number {
  // SequenceMatcher(None, a, b) without junk (names are far shorter than the
  // 200-element autojunk threshold): the total size of the matching blocks.
  const b2j = new Map<string, number[]>();
  b.forEach((ch, j) => {
    const list = b2j.get(ch);
    if (list) list.push(j); else b2j.set(ch, [j]);
  });
  const longest = (alo: number, ahi: number, blo: number, bhi: number): [number, number, number] => {
    let besti = alo, bestj = blo, bestsize = 0;
    let j2len = new Map<number, number>();
    for (let i = alo; i < ahi; i++) {
      const newj2len = new Map<number, number>();
      for (const j of b2j.get(a[i]) ?? []) {
        if (j < blo) continue;
        if (j >= bhi) break;
        const k = (j2len.get(j - 1) ?? 0) + 1;
        newj2len.set(j, k);
        if (k > bestsize) {
          besti = i - k + 1; bestj = j - k + 1; bestsize = k;
        }
      }
      j2len = newj2len;
    }
    while (besti > alo && bestj > blo && a[besti - 1] === b[bestj - 1]) {
      besti--; bestj--; bestsize++;
    }
    while (besti + bestsize < ahi && bestj + bestsize < bhi && a[besti + bestsize] === b[bestj + bestsize]) bestsize++;
    return [besti, bestj, bestsize];
  };
  let total = 0;
  const queue: Array<[number, number, number, number]> = [[0, a.length, 0, b.length]];
  while (queue.length) {
    const [alo, ahi, blo, bhi] = queue.pop()!;
    const [i, j, k] = longest(alo, ahi, blo, bhi);
    if (k) {
      total += k;
      if (alo < i && blo < j) queue.push([alo, i, blo, j]);
      if (i + k < ahi && j + k < bhi) queue.push([i + k, ahi, j + k, bhi]);
    }
  }
  return total;
}

/** SequenceMatcher(None, candidate, word).ratio() */
export function similarity(candidate: string, word: string): number {
  const a = Array.from(candidate);
  const b = Array.from(word);
  const length = a.length + b.length;
  return length ? (2.0 * matchingCharacters(a, b)) / length : 1.0;
}

/** difflib.get_close_matches(word, candidates, n=1, cutoff=0.6)[0], or undefined. */
export function closestMatch(word: string, candidates: Iterable<string>, cutoff = 0.6): string | undefined {
  let best: { score: number; text: string } | undefined;
  for (const candidate of candidates) {
    const score = similarity(candidate, word);
    if (score < cutoff) continue;
    // heapq.nlargest over (score, candidate): ties go to the larger string.
    if (!best || score > best.score || (score === best.score && candidate > best.text)) best = { score, text: candidate };
  }
  return best?.text;
}

/** ` (did you mean 'x'?)` when a candidate is close to *name*, else ''. */
export function didYouMean(name: string, candidates: Iterable<string>): string {
  const close = closestMatch(name, candidates);
  return close !== undefined ? ` (did you mean '${close}'?)` : '';
}
