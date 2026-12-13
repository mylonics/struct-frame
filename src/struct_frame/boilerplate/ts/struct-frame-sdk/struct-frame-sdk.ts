// Struct Frame SDK Client
// High-level interface for sending and receiving framed messages

import { ITransport, SendResult } from './transport';
import { FrameMsgInfo } from '../frame-base';
import { MessageBase } from '../struct-base';
import {
  FrameProfileConfig,
  GetMessageInfo,
  AccumulatingReader,
  ParserDiagnostics,
  encodeMessage,
} from '../frame-profiles';
import { NodeEvents, SystemNode, SystemNodeOptions } from '../system-node';
import { ClockUs, LatencyProbe, LatencyReport, usToBigInt } from '../latency';

/**
 * Message handler callback type
 */
export type MessageHandler<T = any> = (message: T, msgId: number) => void;

/**
 * Message codec interface - deserializes raw bytes into message objects
 */
export interface MessageCodec<T = any> {
  getMsgId(): number;
  deserialize(data: Uint8Array): T;
}

/**
 * Per-send options. Without a node, seq / sysId / compId default to 0. With a node
 * (StructFrameSdkConfig.node) they default to the node's shared transmit sequence and its ids.
 */
export interface SendOptions {
  seq?: number;
  sysId?: number;
  compId?: number;
}

/**
 * The SDK's SystemNode (heartbeat, peer tracking; see SystemNode). Opt-in via
 * StructFrameSdkConfig.node.
 */
export interface SdkNodeOptions extends SystemNodeOptions {
  /** Node event callbacks (also settable later through `sdk.node.events`). */
  events?: NodeEvents;
  /** How often the SDK calls node.poll while connected, in ms (default 10). */
  pollIntervalMs?: number;
  /** Millisecond clock for feed/poll (default: performance.now() since the SDK was created). */
  clock?: () => number;
}

/** Options of StructFrameSdk.latency. */
export interface LatencyOptions {
  /** [sys, comp] of the node that should answer; [0, 0] (the default) lets any node answer. */
  target?: readonly [number, number];
  /** A Ping unanswered this long is lost (default 1000 ms). */
  timeoutMs?: number;
  /** Microsecond clock of the round trips (default: performance.now() x 1000). */
  clockUs?: ClockUs;
}

/**
 * Struct Frame SDK Configuration
 */
export interface StructFrameSdkConfig {
  /** Transport layer */
  transport: ITransport;
  /** Frame profile configuration (e.g. ProfileStandardConfig) */
  profile: FrameProfileConfig;
  /** Callback for looking up message metadata by ID */
  getMessageInfo?: GetMessageInfo;
  /** Enable debug logging */
  debug?: boolean;
  /**
   * Called with any transport error, handler exception, or deserialization
   * failure. Without it these are only visible when `debug` is on, so
   * production code cannot tell that a message was dropped. Must not throw.
   */
  onError?: (error: unknown) => void;
  /**
   * Own a SystemNode: received system messages go to it before any message-id dispatch, its
   * heartbeat is polled from a timer while connected, its frames go out through the transport,
   * and send() uses its transmit sequence. Without it the SDK ignores system messages.
   */
  node?: SdkNodeOptions;
}

/**
 * Main SDK Client
 */
export class StructFrameSdk {
  private transport: ITransport;
  private profile: FrameProfileConfig;
  private getMessageInfo?: GetMessageInfo;
  private reader: AccumulatingReader;
  private debug: boolean;
  private messageHandlers: Map<number, MessageHandler[]> = new Map();
  private messageCodecs: Map<number, MessageCodec> = new Map();
  private onError?: (error: unknown) => void;
  private readonly _node?: SystemNode;
  private readonly pollIntervalMs: number;
  private readonly clock: () => number;
  private pollTimer?: ReturnType<typeof setInterval>;
  // While sendRaw() is inside node.send(), the transport promise of its frame (the node's
  // write callback is synchronous).
  private capturing = false;
  private captured: Promise<number> | null = null;
  private capturedLength = 0;

  constructor(config: StructFrameSdkConfig) {
    this.transport = config.transport;
    this.profile = config.profile;
    this.getMessageInfo = config.getMessageInfo;
    this.reader = new AccumulatingReader(config.profile, config.getMessageInfo);
    this.debug = config.debug ?? false;
    this.onError = config.onError;
    const nodeOptions = config.node;
    this.pollIntervalMs = nodeOptions?.pollIntervalMs ?? 10;
    if (nodeOptions?.clock) {
      this.clock = nodeOptions.clock;
    } else {
      const start = performance.now();
      this.clock = () => Math.floor(performance.now() - start);
    }
    if (nodeOptions) {
      this._node = new SystemNode(config.profile, config.getMessageInfo,
        (frame) => this.nodeWrite(frame), nodeOptions);
      if (nodeOptions.events) this._node.events = nodeOptions.events;
    }

    this.transport.onData((data) => this.handleIncomingData(data));
    this.transport.onError((error) => this.handleError(error));
    this.transport.onClose(() => this.handleClose());
  }

  /**
   * Connect to the transport
   */
  async connect(): Promise<void> {
    await this.transport.connect();
    this.log('Connected');
    this.startPolling();
  }

  /**
   * Disconnect from the transport
   */
  async disconnect(): Promise<void> {
    this.stopPolling();
    await this.transport.disconnect();
    this.log('Disconnected');
  }

  /** The SDK's SystemNode (peers, events, state, diagnostics), when configured with `node`. */
  get node(): SystemNode | undefined {
    return this._node;
  }

  /**
   * Measure round-trip times with Ping/Pong (conformance section 9.6) through the SDK's node:
   * send `count` Pings `intervalMs` apart, each with `padding` bytes of tail, wait for the
   * answers (at most `options.timeoutMs` after the last Ping) and return the LatencyReport.
   * Every node answers Pings by default (SystemNode.respondToPing). Needs a connected SDK
   * with a node; run one measurement at a time. Pings the link refuses are not sent and not
   * counted.
   */
  async latency(count = 10, intervalMs = 10, padding = 0, options: LatencyOptions = {}): Promise<LatencyReport> {
    const node = this._node;
    if (!node) throw new Error('latency() needs an SDK with a node (StructFrameSdkConfig.node)');
    const timeoutMs = options.timeoutMs ?? 1000;
    const clockUs = options.clockUs ?? (() => Math.floor(performance.now() * 1000));
    const probe = new LatencyProbe(node, clockUs, {
      target: options.target, padding, timeoutUs: Math.round(timeoutMs * 1000),
    });
    const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
    for (let i = 0; i < count; i++) {
      probe.send();
      if (i + 1 < count) await sleep(intervalMs);
    }
    // Wait for the answers; a Ping still out timeoutMs after the last one is lost.
    const lastUs = usToBigInt(clockUs());
    const timeoutUs = BigInt(Math.round(timeoutMs * 1000));
    const end = performance.now() + timeoutMs + 50;   // in case clockUs does not advance
    while (probe.outstanding > 0 && usToBigInt(clockUs()) - lastUs <= timeoutUs && performance.now() < end) {
      await sleep(Math.max(1, Math.min(intervalMs, 5)));
    }
    probe.expire();
    return probe.report();
  }

  /**
   * Receive-side diagnostics (a snapshot). With a node this is the node's diagnostics
   * (NodeDiagnostics: the reader counters plus rx/tx and dropped-peer counters).
   */
  get diagnostics(): ParserDiagnostics {
    return this._node ? this._node.diagnostics : this.reader.diagnostics;
  }

  /**
   * Register a message codec for automatic deserialization
   */
  registerCodec<T>(codec: MessageCodec<T>): void {
    this.messageCodecs.set(codec.getMsgId(), codec);
  }

  /**
   * Subscribe to messages with a specific message ID.
   * Returns an unsubscribe function.
   */
  subscribe<T = any>(msgId: number, handler: MessageHandler<T>): () => void {
    if (!this.messageHandlers.has(msgId)) {
      this.messageHandlers.set(msgId, []);
    }
    this.messageHandlers.get(msgId)!.push(handler);
    this.log(`Subscribed to message ID ${msgId}`);
    return () => {
      const handlers = this.messageHandlers.get(msgId);
      if (handlers) {
        const index = handlers.indexOf(handler);
        if (index > -1) {
          handlers.splice(index, 1);
        }
      }
    };
  }

  /**
   * Send a raw pre-serialized payload, framing it with the configured profile.
   */
  async sendRaw(msgId: number, data: Uint8Array, options: SendOptions = {}): Promise<SendResult> {
    const info = this.getMessageInfo?.(msgId);
    // encodeMessage only reads _buffer (bulk-copied into the frame), so pass the
    // caller's payload through directly instead of allocating a defensive copy.
    const wrapper = {
      _buffer: data,
      getMsgId: () => msgId,
      getMagic1: () => info?.magic1 ?? 0,
      getMagic2: () => info?.magic2 ?? 0,
      isVariable: () => false,
    } as unknown as MessageBase;
    if (this._node) return this.sendThroughNode(msgId, wrapper, options);
    const framedData = encodeMessage(this.profile, wrapper, options);
    const attemptedBytes = framedData.length;
    const bytesWritten = await this.transport.send(framedData);
    this.log(`Sent message ID ${msgId}, ${data.length} bytes`);
    return { success: bytesWritten === attemptedBytes, attemptedBytes, bytesWritten };
  }

  /**
   * Send a generated message object. Calls serialize() and reads the static _msgid
   * from the message's class. Optionally accepts an explicit msgId override and/or
   * SendOptions (`send(msg, options)` or `send(msg, msgId, options)`).
   */
  async send<T extends { serialize(): Uint8Array }>(
    message: T, msgIdOrOptions?: number | SendOptions, options?: SendOptions,
  ): Promise<SendResult> {
    const data = message.serialize();
    const msgId = typeof msgIdOrOptions === 'number' ? msgIdOrOptions : undefined;
    const opts = typeof msgIdOrOptions === 'object' ? msgIdOrOptions : options;
    const id = msgId ?? (message.constructor as any)._msgid ?? 0;
    return await this.sendRaw(id, data, opts);
  }

  private async sendThroughNode(msgId: number, wrapper: MessageBase, options: SendOptions): Promise<SendResult> {
    this.capturing = true;
    this.captured = null;
    this.capturedLength = 0;
    let accepted: boolean;
    try {
      accepted = this._node!.send(wrapper, options);
    } finally {
      this.capturing = false;
    }
    const attemptedBytes = this.capturedLength;
    const pending = this.captured;
    this.captured = null;
    if (!accepted || pending === null) {
      this.log(`Message ID ${msgId} not sent: transport not connected`);
      return { success: false, attemptedBytes, bytesWritten: 0 };
    }
    const bytesWritten = await pending;
    this.log(`Sent message ID ${msgId}, ${attemptedBytes} bytes`);
    return { success: bytesWritten === attemptedBytes, attemptedBytes, bytesWritten };
  }

  /**
   * The node's write callback: hand the frame to the transport. Returns false ("would block")
   * when the transport is not connected; transport failures of the node's own frames are
   * reported through onError.
   */
  private nodeWrite(frame: Uint8Array): boolean {
    if (this.capturing) this.capturedLength = frame.length;
    if (!this.transport.isConnected()) return false;
    const pending = this.transport.send(frame);
    if (this.capturing) {
      this.captured = pending;
    } else {
      pending.catch((error: unknown) => this.raiseError(error));
    }
    return true;
  }

  private startPolling(): void {
    if (!this._node || this.pollTimer !== undefined) return;
    const node = this._node;
    const poll = () => {
      try {
        node.poll(this.clock());
      } catch (error) {
        this.raiseError(error);
      }
    };
    poll();
    this.pollTimer = setInterval(poll, this.pollIntervalMs);
    // Do not keep the process alive just for heartbeats; the transport does that.
    (this.pollTimer as { unref?: () => void }).unref?.();
  }

  private stopPolling(): void {
    if (this.pollTimer !== undefined) {
      clearInterval(this.pollTimer);
      this.pollTimer = undefined;
    }
  }

  /**
   * Send a request message and await a matching response.
   *
   * Subscribes a one-shot handler for `responseMsgId`, sends the request, then
   * waits up to `options.timeout` seconds (default 5) for a response that
   * satisfies the optional `match` predicate.  The subscription is always
   * cleaned up regardless of outcome.
   *
   * @param requestMsg    Message to send (must have serialize() and a static _msgid).
   * @param responseMsgId msg_id of the expected response type.
   * @param options.match Optional predicate; if omitted the first response wins.
   * @param options.timeout Seconds before the returned Promise rejects (default 5).
   * @param options.requestMsgId Override the msg_id used when sending (defaults to
   *                             requestMsg.constructor._msgid).
   */
  request<TResp>(
    requestMsg: { serialize(): Uint8Array },
    responseMsgId: number,
    options?: {
      match?: (resp: TResp) => boolean;
      timeout?: number;
      requestMsgId?: number;
    },
  ): Promise<TResp> {
    const timeoutMs = (options?.timeout ?? 5) * 1000;

    return new Promise<TResp>((resolve, reject) => {
      let timer: ReturnType<typeof setTimeout>;

      const unsubscribe = this.subscribe<TResp>(responseMsgId, (message) => {
        if (!options?.match || options.match(message)) {
          clearTimeout(timer);
          unsubscribe();
          resolve(message);
        }
      });

      timer = setTimeout(() => {
        unsubscribe();
        reject(new Error(
          `No response (msgId=${responseMsgId}) within ${options?.timeout ?? 5}s`,
        ));
      }, timeoutMs);

      const msgId =
        options?.requestMsgId ??
        (requestMsg.constructor as { _msgid?: number })._msgid;
      if (msgId == null) {
        clearTimeout(timer);
        unsubscribe();
        reject(new Error(
          'request() requires options.requestMsgId or a static _msgid on the message class',
        ));
        return;
      }
      this.sendRaw(msgId, requestMsg.serialize()).catch((err: unknown) => {
        clearTimeout(timer);
        unsubscribe();
        reject(err);
      });
    });
  }

  /**
   * Check if connected
   */
  isConnected(): boolean {
    return this.transport.isConnected();
  }

  private handleIncomingData(data: Uint8Array): void {
    if (this._node) {
      // The node handles system messages and returns the application frames.
      let frames: FrameMsgInfo[];
      try {
        frames = this._node.feed(data, this.clock());
      } catch (error) {
        this.raiseError(error);
        return;
      }
      for (const frame of frames) this.dispatch(frame);
      return;
    }
    this.reader.addData(data);
    let result: FrameMsgInfo | null;
    while ((result = this.reader.tryNext()) !== null) {
      if (!result.valid) {
        // Surfaced CRC failure / resync — the reader has already skipped it; keep draining
        // so frames that arrive after a corrupt one are still delivered.
        this.log(`Skipping invalid frame (status ${result.status})`);
        continue;
      }
      this.dispatch(result);
    }
  }

  private dispatch(result: FrameMsgInfo): void {
    this.log(`Received message ID ${result.msgId}, ${result.msgLen} bytes`);
    const handlers = this.messageHandlers.get(result.msgId);
    if (handlers && handlers.length > 0) {
      let message: any = result.msgData;
      const codec = this.messageCodecs.get(result.msgId);
      if (codec) {
        try {
          message = codec.deserialize(result.msgData);
        } catch (error) {
          // Do not fall through with the raw payload: handlers registered
          // through a codec expect the decoded type, and handing them raw
          // bytes only turns one silent failure into two.
          this.log(`Failed to deserialize message ID ${result.msgId}: ${error}`);
          this.raiseError(error);
          return;
        }
      }
      // Iterate a snapshot: a handler that unsubscribes during dispatch (e.g. the
      // one-shot handler registered by request()) splices the live array, which
      // would otherwise skip the next handler for this same message.
      const snapshot = handlers.slice();
      for (let i = 0; i < snapshot.length; i++) {
        try {
          snapshot[i](message, result.msgId);
        } catch (error) {
          // Keep dispatching to the remaining handlers, but surface the fault.
          this.log(`Handler error for message ID ${result.msgId}: ${error}`);
          this.raiseError(error);
        }
      }
    }
  }

  private handleError(error: Error): void {
    this.log(`Transport error: ${error.message}`);
    this.raiseError(error);
  }

  /** Publish an error to the configured onError callback, if any. */
  private raiseError(error: unknown): void {
    if (!this.onError) return;
    try {
      this.onError(error);
    } catch (err) {
      this.log(`onError callback threw: ${err}`);
    }
  }

  private handleClose(): void {
    this.log('Transport closed');
    this.stopPolling();
    this.reader = new AccumulatingReader(this.profile, this.getMessageInfo);
  }

  private log(message: string): void {
    if (this.debug) {
      console.log(`[StructFrameSdk] ${message}`);
    }
  }
}
