// Minimal JSON-RPC client that drives the built language server over stdio.
// Not a test file itself (no .test suffix), shared by the *.test.ts files.
import assert = require('node:assert/strict');
import { spawn, ChildProcessWithoutNullStreams } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

export interface Diagnostic {
  message: string;
  code?: string | number;
  data?: unknown;
  source?: string;
  severity?: number;
  range: { start: { line: number; character: number }; end: { line: number; character: number } };
}

export type JsonRpcMessage = {
  id?: number;
  method?: string;
  result?: unknown;
  error?: { message: string };
  params?: { uri?: string; diagnostics?: Diagnostic[]; [key: string]: unknown };
};

export interface StartOptions {
  initializationOptions?: unknown;
  /** Extra client capabilities (merged into the defaults). */
  capabilities?: Record<string, unknown>;
  env?: NodeJS.ProcessEnv;
}

/** editors/vscode */
export const EXTENSION_ROOT = resolve(__dirname, '..', '..', '..');
/** The struct-frame repository root. */
export const REPO_ROOT = resolve(EXTENSION_ROOT, '..', '..');

export interface LspClient {
  process: ChildProcessWithoutNullStreams;
  request: (method: string, params: unknown) => Promise<JsonRpcMessage>;
  notify: (method: string, params: unknown) => void;
  /** Open a file and resolve with the first diagnostics published for it. */
  open: (filePath: string) => Promise<{ uri: string; diagnostics: Diagnostic[] }>;
  /** Open a document with the given text (the file need not exist). */
  openText: (filePath: string, text: string) => Promise<{ uri: string; diagnostics: Diagnostic[] }>;
  /** Replace a document's text and resolve with the diagnostics published for it. */
  change: (uri: string, text: string) => Promise<Diagnostic[]>;
  /** Notifications and requests the server sent to the client, in order. */
  received: JsonRpcMessage[];
  close: () => void;
}

export async function startServer(rootPath: string = EXTENSION_ROOT, options: StartOptions = {}): Promise<LspClient> {
  const serverPath = resolve(__dirname, '..', 'server.js');
  assert.equal(existsSync(serverPath), true, `server not built: ${serverPath}`);
  const server = spawn(process.execPath, [serverPath, '--stdio'], { env: { ...process.env, ...options.env } });
  const received: JsonRpcMessage[] = [];
  let buffer = Buffer.alloc(0);
  let nextId = 1;
  const responses = new Map<number, (message: JsonRpcMessage) => void>();
  const diagnosticWaiters = new Map<string, (diagnostics: Diagnostic[]) => void>();

  server.stdout.on('data', chunk => {
    buffer = Buffer.concat([buffer, chunk]);
    for (;;) {
      const separator = buffer.indexOf(Buffer.from('\r\n\r\n'));
      if (separator < 0) break;
      const header = buffer.subarray(0, separator).toString();
      const match = header.match(/Content-Length: (\d+)/);
      if (!match) break;
      const length = Number(match[1]);
      const bodyStart = separator + 4;
      if (buffer.length - bodyStart < length) break;
      const message = JSON.parse(buffer.subarray(bodyStart, bodyStart + length).toString()) as JsonRpcMessage;
      buffer = buffer.subarray(bodyStart + length);
      if (message.id !== undefined && message.method === undefined) {
        responses.get(message.id)?.(message);
        responses.delete(message.id);
      } else if (message.id !== undefined && message.method !== undefined) {
        // A request from the server: record it and answer like a minimal client.
        received.push(message);
        const result = message.method === 'workspace/applyEdit' ? { applied: true } : null;
        write({ jsonrpc: '2.0', id: message.id, result });
      } else if (message.method === 'textDocument/publishDiagnostics' && message.params?.uri) {
        const waiter = diagnosticWaiters.get(message.params.uri);
        diagnosticWaiters.delete(message.params.uri);
        waiter?.(message.params.diagnostics ?? []);
      } else if (message.method) {
        received.push(message);
      }
    }
  });

  const write = (message: unknown): void => {
    const body = Buffer.from(JSON.stringify(message));
    server.stdin.write(Buffer.concat([Buffer.from(`Content-Length: ${body.length}\r\n\r\n`), body]));
  };
  const request = (method: string, params: unknown): Promise<JsonRpcMessage> => new Promise(resolveResponse => {
    const id = nextId++;
    responses.set(id, resolveResponse);
    write({ jsonrpc: '2.0', id, method, params });
  });
  const notify = (method: string, params: unknown): void => write({ jsonrpc: '2.0', method, params });
  const versions = new Map<string, number>();
  const openText = (filePath: string, text: string): Promise<{ uri: string; diagnostics: Diagnostic[] }> => {
    const uri = pathToFileURL(filePath).href;
    const published = new Promise<Diagnostic[]>(resolveDiagnostics => diagnosticWaiters.set(uri, resolveDiagnostics));
    versions.set(uri, 1);
    notify('textDocument/didOpen', { textDocument: { uri, languageId: 'struct-frame', version: 1, text } });
    return published.then(diagnostics => ({ uri, diagnostics }));
  };
  const open = (filePath: string): Promise<{ uri: string; diagnostics: Diagnostic[] }> => openText(filePath, readFileSync(filePath, 'utf8'));
  const change = (uri: string, text: string): Promise<Diagnostic[]> => {
    const version = (versions.get(uri) ?? 1) + 1;
    versions.set(uri, version);
    const published = new Promise<Diagnostic[]>(resolveDiagnostics => diagnosticWaiters.set(uri, resolveDiagnostics));
    notify('textDocument/didChange', { textDocument: { uri, version }, contentChanges: [{ text }] });
    return published;
  };

  const rootUri = pathToFileURL(rootPath).href;
  const initialize = await request('initialize', {
    processId: null,
    rootUri,
    capabilities: { workspace: { configuration: false, workspaceFolders: false }, ...options.capabilities },
    initializationOptions: options.initializationOptions,
    workspaceFolders: [{ uri: rootUri, name: 'struct-frame' }]
  });
  assert.ok(initialize.result);
  notify('initialized', {});

  return { process: server, request, notify, open, openText, change, received, close: () => server.kill() };
}
