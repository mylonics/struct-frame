"use strict";
// Struct Frame SDK Client
// High-level interface for sending and receiving framed messages
Object.defineProperty(exports, "__esModule", { value: true });
exports.StructFrameSdk = void 0;
const frame_profiles_1 = require("../frame-profiles");
const system_node_1 = require("../system-node");
const latency_1 = require("../latency");
/**
 * Main SDK Client
 */
class StructFrameSdk {
    constructor(config) {
        this.messageHandlers = new Map();
        this.messageCodecs = new Map();
        // While sendRaw() is inside node.send(), the transport promise of its frame (the node's
        // write callback is synchronous).
        this.capturing = false;
        this.captured = null;
        this.capturedLength = 0;
        this.transport = config.transport;
        this.profile = config.profile;
        this.getMessageInfo = config.getMessageInfo;
        this.reader = new frame_profiles_1.AccumulatingReader(config.profile, config.getMessageInfo);
        this.debug = config.debug ?? false;
        this.onError = config.onError;
        const nodeOptions = config.node;
        this.pollIntervalMs = nodeOptions?.pollIntervalMs ?? 10;
        if (nodeOptions?.clock) {
            this.clock = nodeOptions.clock;
        }
        else {
            const start = performance.now();
            this.clock = () => Math.floor(performance.now() - start);
        }
        if (nodeOptions) {
            this._node = new system_node_1.SystemNode(config.profile, config.getMessageInfo, (frame) => this.nodeWrite(frame), nodeOptions);
            if (nodeOptions.events)
                this._node.events = nodeOptions.events;
        }
        this.transport.onData((data) => this.handleIncomingData(data));
        this.transport.onError((error) => this.handleError(error));
        this.transport.onClose(() => this.handleClose());
    }
    /**
     * Connect to the transport
     */
    async connect() {
        await this.transport.connect();
        this.log('Connected');
        this.startPolling();
    }
    /**
     * Disconnect from the transport
     */
    async disconnect() {
        this.stopPolling();
        await this.transport.disconnect();
        this.log('Disconnected');
    }
    /** The SDK's SystemNode (peers, events, state, diagnostics), when configured with `node`. */
    get node() {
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
    async latency(count = 10, intervalMs = 10, padding = 0, options = {}) {
        const node = this._node;
        if (!node)
            throw new Error('latency() needs an SDK with a node (StructFrameSdkConfig.node)');
        const timeoutMs = options.timeoutMs ?? 1000;
        const clockUs = options.clockUs ?? (() => Math.floor(performance.now() * 1000));
        const probe = new latency_1.LatencyProbe(node, clockUs, {
            target: options.target, padding, timeoutUs: Math.round(timeoutMs * 1000),
        });
        const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
        for (let i = 0; i < count; i++) {
            probe.send();
            if (i + 1 < count)
                await sleep(intervalMs);
        }
        // Wait for the answers; a Ping still out timeoutMs after the last one is lost.
        const lastUs = (0, latency_1.usToBigInt)(clockUs());
        const timeoutUs = BigInt(Math.round(timeoutMs * 1000));
        const end = performance.now() + timeoutMs + 50; // in case clockUs does not advance
        while (probe.outstanding > 0 && (0, latency_1.usToBigInt)(clockUs()) - lastUs <= timeoutUs && performance.now() < end) {
            await sleep(Math.max(1, Math.min(intervalMs, 5)));
        }
        probe.expire();
        return probe.report();
    }
    /**
     * Receive-side diagnostics (a snapshot). With a node this is the node's diagnostics
     * (NodeDiagnostics: the reader counters plus rx/tx and dropped-peer counters).
     */
    get diagnostics() {
        return this._node ? this._node.diagnostics : this.reader.diagnostics;
    }
    /**
     * Register a message codec for automatic deserialization
     */
    registerCodec(codec) {
        this.messageCodecs.set(codec.getMsgId(), codec);
    }
    /**
     * Subscribe to messages with a specific message ID.
     * Returns an unsubscribe function.
     */
    subscribe(msgId, handler) {
        if (!this.messageHandlers.has(msgId)) {
            this.messageHandlers.set(msgId, []);
        }
        this.messageHandlers.get(msgId).push(handler);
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
    async sendRaw(msgId, data, options = {}) {
        const info = this.getMessageInfo?.(msgId);
        // encodeMessage only reads _buffer (bulk-copied into the frame), so pass the
        // caller's payload through directly instead of allocating a defensive copy.
        const wrapper = {
            _buffer: data,
            getMsgId: () => msgId,
            getMagic1: () => info?.magic1 ?? 0,
            getMagic2: () => info?.magic2 ?? 0,
            isVariable: () => false,
        };
        if (this._node)
            return this.sendThroughNode(msgId, wrapper, options);
        const framedData = (0, frame_profiles_1.encodeMessage)(this.profile, wrapper, options);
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
    async send(message, msgIdOrOptions, options) {
        const data = message.serialize();
        const msgId = typeof msgIdOrOptions === 'number' ? msgIdOrOptions : undefined;
        const opts = typeof msgIdOrOptions === 'object' ? msgIdOrOptions : options;
        const id = msgId ?? message.constructor._msgid ?? 0;
        return await this.sendRaw(id, data, opts);
    }
    async sendThroughNode(msgId, wrapper, options) {
        this.capturing = true;
        this.captured = null;
        this.capturedLength = 0;
        let accepted;
        try {
            accepted = this._node.send(wrapper, options);
        }
        finally {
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
    nodeWrite(frame) {
        if (this.capturing)
            this.capturedLength = frame.length;
        if (!this.transport.isConnected())
            return false;
        const pending = this.transport.send(frame);
        if (this.capturing) {
            this.captured = pending;
        }
        else {
            pending.catch((error) => this.raiseError(error));
        }
        return true;
    }
    startPolling() {
        if (!this._node || this.pollTimer !== undefined)
            return;
        const node = this._node;
        const poll = () => {
            try {
                node.poll(this.clock());
            }
            catch (error) {
                this.raiseError(error);
            }
        };
        poll();
        this.pollTimer = setInterval(poll, this.pollIntervalMs);
        // Do not keep the process alive just for heartbeats; the transport does that.
        this.pollTimer.unref?.();
    }
    stopPolling() {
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
    request(requestMsg, responseMsgId, options) {
        const timeoutMs = (options?.timeout ?? 5) * 1000;
        return new Promise((resolve, reject) => {
            let timer;
            const unsubscribe = this.subscribe(responseMsgId, (message) => {
                if (!options?.match || options.match(message)) {
                    clearTimeout(timer);
                    unsubscribe();
                    resolve(message);
                }
            });
            timer = setTimeout(() => {
                unsubscribe();
                reject(new Error(`No response (msgId=${responseMsgId}) within ${options?.timeout ?? 5}s`));
            }, timeoutMs);
            const msgId = options?.requestMsgId ??
                requestMsg.constructor._msgid;
            if (msgId == null) {
                clearTimeout(timer);
                unsubscribe();
                reject(new Error('request() requires options.requestMsgId or a static _msgid on the message class'));
                return;
            }
            this.sendRaw(msgId, requestMsg.serialize()).catch((err) => {
                clearTimeout(timer);
                unsubscribe();
                reject(err);
            });
        });
    }
    /**
     * Check if connected
     */
    isConnected() {
        return this.transport.isConnected();
    }
    handleIncomingData(data) {
        if (this._node) {
            // The node handles system messages and returns the application frames.
            let frames;
            try {
                frames = this._node.feed(data, this.clock());
            }
            catch (error) {
                this.raiseError(error);
                return;
            }
            for (const frame of frames)
                this.dispatch(frame);
            return;
        }
        this.reader.addData(data);
        let result;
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
    dispatch(result) {
        this.log(`Received message ID ${result.msgId}, ${result.msgLen} bytes`);
        const handlers = this.messageHandlers.get(result.msgId);
        if (handlers && handlers.length > 0) {
            let message = result.msgData;
            const codec = this.messageCodecs.get(result.msgId);
            if (codec) {
                try {
                    message = codec.deserialize(result.msgData);
                }
                catch (error) {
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
                }
                catch (error) {
                    // Keep dispatching to the remaining handlers, but surface the fault.
                    this.log(`Handler error for message ID ${result.msgId}: ${error}`);
                    this.raiseError(error);
                }
            }
        }
    }
    handleError(error) {
        this.log(`Transport error: ${error.message}`);
        this.raiseError(error);
    }
    /** Publish an error to the configured onError callback, if any. */
    raiseError(error) {
        if (!this.onError)
            return;
        try {
            this.onError(error);
        }
        catch (err) {
            this.log(`onError callback threw: ${err}`);
        }
    }
    handleClose() {
        this.log('Transport closed');
        this.stopPolling();
        this.reader = new frame_profiles_1.AccumulatingReader(this.profile, this.getMessageInfo);
    }
    log(message) {
        if (this.debug) {
            console.log(`[StructFrameSdk] ${message}`);
        }
    }
}
exports.StructFrameSdk = StructFrameSdk;
