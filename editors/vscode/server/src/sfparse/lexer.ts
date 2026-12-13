// Tokenizer of the struct-frame schema language: a port of
// src/struct_frame/schema/lexer.py (the reference).
//
// Produces a flat token list. Comments are kept as `comment` tokens (the parser decides
// what they document); whitespace is dropped. The text is processed by Unicode code
// point, so columns match the Python front end.
import { DiagnosticSink, Position, pos } from './diagnostics';

export const IDENT = 'ident';
export const INT = 'int';
export const FLOAT = 'float';
export const STRING = 'string';
export const PUNCT = 'punct';
export const COMMENT = 'comment';
export const EOF = 'eof';
export type TokenKind = typeof IDENT | typeof INT | typeof FLOAT | typeof STRING | typeof PUNCT | typeof COMMENT | typeof EOF;

export interface Token {
  kind: TokenKind;
  /** Source text of the token. */
  text: string;
  pos: Position;
  /** INT: bigint, FLOAT: number, STRING: decoded text, IDENT/PUNCT: the text. */
  value: bigint | number | string | null;
  // COMMENT only
  doc: boolean;
  /** Shares its first line with an earlier code token. */
  inline: boolean;
  end_line: number;
  /** Documentation text handed to the generators (doc comments only). */
  ir_text: string | null;
}

/** Column just after the token (code points). */
export function endCol(tok: Token): number {
  return tok.pos.col + Array.from(tok.text).length;
}

/** Length of a string in code points (Python's len()). */
export function cpLength(text: string): number {
  let n = 0;
  for (const _ of text) n++;
  return n;
}

function token(kind: TokenKind, text: string, at: Position, value: Token['value'] = null): Token {
  return { kind, text, pos: at, value, doc: false, inline: false, end_line: 0, ir_text: null };
}

const PUNCT1 = '{}[]()<>,;=@:.-+';
const ESCAPES: Record<string, string> = { n: '\n', r: '\r', t: '\t', '0': '\0', '\\': '\\', '"': '"', "'": "'" };
const HEX = '0123456789abcdefABCDEF';

const isAlpha = (ch: string | undefined): boolean => ch !== undefined && /^\p{L}$/u.test(ch);
const isDigit = (ch: string | undefined): boolean => ch !== undefined && /^\p{Nd}$/u.test(ch);
const isAlnum = (ch: string | undefined): boolean => ch !== undefined && /^[\p{L}\p{N}]$/u.test(ch);
const isAsciiDigit = (ch: string | undefined): boolean => ch !== undefined && ch >= '0' && ch <= '9';

/** Python str.rstrip() */
function rstrip(text: string): string {
  return text.replace(/[\s\u001c-\u001f\u0085]+$/u, '');
}

/** Documentation text for a doc comment (`/// x` -> `// x`, `/** x *\/` -> `/* x *\/`). */
function docIrText(raw: string): string {
  if (raw.startsWith('///')) return '//' + rstrip(raw.substring(3));
  if (raw.startsWith('/**')) return rstrip('/*' + raw.substring(3));
  return rstrip(raw);
}

export function tokenize(source: string, sink: DiagnosticSink): Token[] {
  const text = Array.from(source);
  const tokens: Token[] = [];
  const n = text.length;
  let i = 0;
  let line = 1;
  let lineStart = 0;
  let lastCodeLine = 0;

  const startsWith = (prefix: string, at: number): boolean => {
    for (let k = 0; k < prefix.length; k++) if (text[at + k] !== prefix[k]) return false;
    return true;
  };
  const slice = (a: number, b: number): string => text.slice(a, b).join('');
  const find = (needle: string, from: number): number => {
    for (let k = from; k + needle.length <= n; k++) if (startsWith(needle, k)) return k;
    return -1;
  };

  if (text[0] === '﻿') {
    i = 1;
    lineStart = 1;
  }

  while (i < n) {
    const ch = text[i];
    if (ch === '\n') {
      line++;
      i++;
      lineStart = i;
      continue;
    }
    if (' \t\r\f\v'.includes(ch)) {
      i++;
      continue;
    }

    const start = i;
    const at = pos(line, i - lineStart + 1);

    if (startsWith('//', i)) {
      let j = find('\n', i);
      j = j < 0 ? n : j;
      const raw = slice(i, j).replace(/\r+$/, '');
      const doc = raw.startsWith('///');
      const tok = token(COMMENT, raw, at);
      tok.doc = doc;
      tok.inline = lastCodeLine === line;
      tok.end_line = line;
      tok.ir_text = doc ? docIrText(raw) : null;
      tokens.push(tok);
      i = j;
      continue;
    }
    if (startsWith('/*', i)) {
      let j = find('*/', i + 2);
      let raw: string;
      if (j < 0) {
        sink.error('SF0103', 'unterminated block comment', at, 2, 'close it with */');
        j = n;
        raw = slice(i, n);
      } else {
        j += 2;
        raw = slice(i, j);
      }
      const doc = raw.startsWith('/**') && !raw.startsWith('/**/');
      const rawChars = Array.from(raw);
      const newlines = rawChars.filter(c => c === '\n').length;
      const tok = token(COMMENT, raw, at);
      tok.doc = doc;
      tok.inline = lastCodeLine === line;
      tok.end_line = line + newlines;
      tok.ir_text = doc ? docIrText(raw) : null;
      tokens.push(tok);
      if (newlines) {
        line += newlines;
        lineStart = start + rawChars.lastIndexOf('\n') + 1;
      }
      i = j;
      continue;
    }

    if (isAlpha(ch) || ch === '_') {
      let j = i + 1;
      while (j < n && (isAlnum(text[j]) || text[j] === '_')) j++;
      const word = slice(i, j);
      tokens.push(token(IDENT, word, at, word));
      lastCodeLine = line;
      i = j;
      continue;
    }

    if (isDigit(ch)) {
      const [j, tok] = lexNumber(text, i, at, sink);
      tokens.push(tok);
      lastCodeLine = line;
      i = j;
      continue;
    }

    if (ch === '"') {
      const [j, tok] = lexString(text, i, at, sink);
      tokens.push(tok);
      lastCodeLine = line;
      i = j;
      continue;
    }

    if (ch === '-' && text[i + 1] === '>') {
      tokens.push(token(PUNCT, '->', at, '->'));
      lastCodeLine = line;
      i += 2;
      continue;
    }
    if (PUNCT1.includes(ch)) {
      tokens.push(token(PUNCT, ch, at, ch));
      lastCodeLine = line;
      i++;
      continue;
    }

    if (ch === "'") {
      sink.error('SF0105', 'strings use double quotes', at, 1, 'write "..." instead of \'...\'');
    } else {
      sink.error('SF0101', `unexpected character ${pyRepr(ch)}`, at, 1);
    }
    i++;
  }

  tokens.push(token(EOF, '', pos(line, i - lineStart + 1)));
  return tokens;
}

/** Python repr() of a one-character string. */
function pyRepr(ch: string): string {
  const cp = ch.codePointAt(0)!;
  let body: string;
  if (ch === '\\') body = '\\\\';
  else if (ch === '\n') body = '\\n';
  else if (ch === '\r') body = '\\r';
  else if (ch === '\t') body = '\\t';
  else if (cp < 0x20 || cp === 0x7f) body = `\\x${cp.toString(16).padStart(2, '0')}`;
  else if (cp >= 0x80 && cp < 0xa0) body = `\\x${cp.toString(16).padStart(2, '0')}`;
  else if (cp === 0xad) body = '\\xad';
  else if (!/^[\p{L}\p{M}\p{N}\p{P}\p{S} ]$/u.test(ch)) {
    body = cp <= 0xff ? `\\x${cp.toString(16).padStart(2, '0')}`
      : cp <= 0xffff ? `\\u${cp.toString(16).padStart(4, '0')}`
      : `\\U${cp.toString(16).padStart(8, '0')}`;
  } else body = ch;
  const quote = ch === "'" ? '"' : "'";
  return `${quote}${body}${quote}`;
}

function lexNumber(text: string[], i: number, at: Position, sink: DiagnosticSink): [number, Token] {
  const n = text.length;
  let j = i;
  let base = 10;
  let digits = '0123456789_';
  const two = (text[i] ?? '') + (text[i + 1] ?? '');
  if (two === '0x' || two === '0X') { base = 16; j = i + 2; digits = '0123456789abcdefABCDEF_'; }
  else if (two === '0b' || two === '0B') { base = 2; j = i + 2; digits = '01_'; }
  else if (two === '0o' || two === '0O') { base = 8; j = i + 2; digits = '01234567_'; }
  let k = j;
  while (k < n && digits.includes(text[k])) k++;
  let isFloat = false;
  if (base === 10) {
    if (k < n && text[k] === '.' && k + 1 < n && isDigit(text[k + 1])) {
      isFloat = true;
      k++;
      while (k < n && (isDigit(text[k]) || text[k] === '_')) k++;
    }
    if (k < n && (text[k] === 'e' || text[k] === 'E')) {
      let m = k + 1;
      if (m < n && (text[m] === '+' || text[m] === '-')) m++;
      if (m < n && isDigit(text[m])) {
        isFloat = true;
        k = m;
        while (k < n && isDigit(text[k])) k++;
      }
    }
  }
  let end = k;
  while (end < n && (isAlnum(text[end]) || text[end] === '_')) end++;
  const raw = text.slice(i, end).join('');
  const rawLen = end - i;
  if (end !== k || (base !== 10 && k === j)) {
    sink.error('SF0102', `invalid number literal '${raw}'`, at, rawLen);
    return [end, token(INT, raw, at, 0n)];
  }
  const body = raw.replace(/_/g, '');
  if (raw.includes('__') || raw.endsWith('_')) {
    sink.error('SF0102', `invalid number literal '${raw}' (misplaced '_')`, at, rawLen);
  }
  if (isFloat) return [end, token(FLOAT, raw, at, Number(body))];
  if (base === 10 && body.length > 1 && body.startsWith('0')) {
    sink.error('SF0102', `invalid number literal '${raw}' (leading zero)`, at, rawLen,
      'write 0o17 for octal, or drop the leading zero');
    return [end, token(INT, raw, at, BigInt(body))];
  }
  if (base === 10) {
    // Python's int() also reads non-ASCII decimal digits; those never reach here in
    // practice (they are not valid in a struct-frame schema), so read them as 0.
    return [end, token(INT, raw, at, Array.from(body).every(isAsciiDigit) ? BigInt(body) : 0n)];
  }
  const prefix = base === 16 ? '0x' : base === 2 ? '0b' : '0o';
  return [end, token(INT, raw, at, BigInt(prefix + body.substring(2)))];
}

function lexString(text: string[], i: number, at: Position, sink: DiagnosticSink): [number, Token] {
  const n = text.length;
  let j = i + 1;
  let out = '';
  while (j < n) {
    const ch = text[j];
    if (ch === '"') return [j + 1, token(STRING, text.slice(i, j + 1).join(''), at, out)];
    if (ch === '\n') break;
    if (ch === '\\') {
      if (j + 1 >= n) break;
      const esc = text[j + 1];
      if (esc in ESCAPES) {
        out += ESCAPES[esc];
        j += 2;
        continue;
      }
      if (esc === 'x') {
        const hexd = text.slice(j + 2, j + 4).join('');
        if (hexd.length === 2 && Array.from(hexd).every(c => HEX.includes(c))) {
          const code = parseInt(hexd, 16);
          if (code > 0x7f) {
            const col = at.col + (j - i);
            sink.error('SF0104', `'\\x${hexd}' is not ASCII; strings are UTF-8 text`, pos(at.line, col), 4,
              `write \\u00${hexd.toUpperCase()} for the code point, or a byte array such as [0x${hexd.toUpperCase()}] for raw bytes`);
          }
          out += String.fromCodePoint(code);
          j += 4;
          continue;
        }
      }
      if (esc === 'u') {
        const hexd = text.slice(j + 2, j + 6).join('');
        if (hexd.length === 4 && Array.from(hexd).every(c => HEX.includes(c))) {
          out += String.fromCharCode(parseInt(hexd, 16));
          j += 6;
          continue;
        }
      }
      const col = at.col + (j - i);
      sink.error('SF0104', `invalid escape sequence '\\${esc}'`, pos(at.line, col), 2,
        'valid escapes: \\n \\r \\t \\0 \\\\ \\" \\\' \\xNN \\uNNNN');
      j += 2;
      continue;
    }
    out += ch;
    j++;
  }
  sink.error('SF0103', 'unterminated string literal', at, 1, 'close it with "');
  return [j, token(STRING, text.slice(i, j).join(''), at, out)];
}
