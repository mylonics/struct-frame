/**
 * SystemNode: one endpoint of a struct-frame link, with the heartbeat service.
 *
 * The node is sans-IO. It owns a frame reader (system messages delivered), the transmit
 * sequence counter and the node's (sysId, compId); the application gives it received bytes
 * (feed), drives its timers (poll) and supplies a `write(frame) => boolean` callback that
 * returns false when the link would block. The node never reads a clock: every call takes the
 * time in milliseconds, and all time and counter arithmetic is wrap-safe u32 (u32Diff), so a
 * 32-bit tick counter works.
 *
 * Application frames pass through feed; system messages go to the node's services. The
 * heartbeat service sends Heartbeat (and optionally LinkStats) every intervalMs once enabled,
 * and tracks the heartbeats of the peers it hears whether or not it sends its own.
 * The behaviour is specified in conformance section 9.5; every runtime implements it
 * identically and tests/test_node_cross_lang.py compares them.
 */

import type { FrameMsgInfo } from './frame-base';
import { AccumulatingReader, encodeMessage } from './frame-profiles';
import type { FrameProfileConfig, GetMessageInfo, ParserDiagnostics } from './frame-profiles';
import { decodeSystemMessage, encodeSystemMessage, systemMessageClass, tailLimit } from './system-frames';
import type { SystemMessage } from './system-frames';
import type { MessageBase } from './struct-base';
import * as sf from './sf-system.structframe';

const U64 = (1n << 64n) - 1n;

/** Signed `a - b` of two u32 values (times or counters that may have wrapped). */
export function u32Diff(a: number, b: number): number {
    return (a - b) | 0;
}

/** A package for combineWireHashes: its id (none counts as 0), name and WIRE_HASH. */
export interface WirePackage {
    packageId?: number | null;
    name: string;
    wireHash: number;
}

/**
 * The wire hash of several packages together, for a node whose schema spans them: FNV-1a-32
 * over each package's WIRE_HASH as a little-endian u32, in order of package id and then name;
 * one package's combined hash is its own. The generated barrel's WIRE_HASH is this value over
 * every package generated with it.
 */
export function combineWireHashes(packages: readonly WirePackage[]): number {
    if (packages.length === 1) return packages[0].wireHash >>> 0;
    const ordered = [...packages].sort((a, b) =>
        ((a.packageId ?? 0) - (b.packageId ?? 0)) || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
    let h = 0x811c9dc5;
    for (const p of ordered) {
        const value = p.wireHash >>> 0;
        for (let i = 0; i < 4; i++) {
            h = Math.imul(h ^ ((value >>> (8 * i)) & 0xff), 0x01000193) >>> 0;
        }
    }
    return h;
}

/** What the node knows about a node it hears heartbeats from. */
export class Peer {
    up = false;
    lastMs = 0;
    counter = 0;
    uptimeMs = 0;
    intervalMs = 0;
    state = 0;
    wireHash = 0;
    nodeType = 0;
    flags = 0;
    protocolVersion = 0;
    /** Heartbeats missed while the peer was up (u32). */
    lost = 0;
    lastLinkStats: sf.LinkStats | null = null;

    constructor(readonly sysId: number, readonly compId: number) {}
}

/** Callbacks of a SystemNode. Assign the ones you need; each receives the Peer first. */
export interface NodeEvents {
    onPeerUp?: (peer: Peer) => void;
    onPeerDown?: (peer: Peer) => void;
    onRestart?: (peer: Peer) => void;
    onStateChange?: (peer: Peer, oldState: number) => void;
    onSchemaMismatch?: (peer: Peer, theirHash: number) => void;
    onLinkStats?: (peer: Peer, stats: sf.LinkStats) => void;
}

/** Heartbeat service settings. `enabled` controls sending only; peers are always tracked. */
export class HeartbeatConfig {
    enabled = false;
    /** u16. */
    intervalMs = 1000;
    /** u8. */
    nodeType = 0;
    /** LinkStats after every Nth heartbeat (0 = off). */
    statsEvery = 0;
    /** A peer is down after timeoutFactor x its advertised interval. */
    timeoutFactor = 3;

    constructor(init: Partial<HeartbeatConfig> = {}) {
        Object.assign(this, init);
    }
}

/** Reader diagnostics plus the node's own counters. */
export interface NodeDiagnostics extends ParserDiagnostics {
    rxBytes: bigint;
    rxFrames: number;
    txBytes: bigint;
    txFrames: number;
    peersDropped: number;
}

/**
 * Handler of a system message other than Heartbeat and LinkStats (see SystemNode.register).
 * A `capability` property (or the capability given to register) is added to the heartbeat
 * flags.
 */
export interface SystemHandler {
    (frame: FrameMsgInfo, message: SystemMessage, tail: Uint8Array, nowMs: number): void;
    capability?: number;
}

export interface SystemNodeOptions {
    sysId?: number;
    compId?: number;
    /** This node's wire hash (0 = unknown; never reported as a mismatch). */
    wireHash?: number;
    /** Peer table capacity (default 16); heartbeats from further peers are counted and dropped. */
    maxPeers?: number;
    /** The reader's buffer size (default 2048). */
    bufferSize?: number;
    heartbeat?: HeartbeatConfig | Partial<HeartbeatConfig>;
}

/** A link endpoint: frame reader, transmit sequence, identity and the heartbeat service. */
export class SystemNode {
    readonly config: FrameProfileConfig;
    readonly sysId: number;
    readonly compId: number;
    readonly wireHash: number;
    heartbeat: HeartbeatConfig;
    /** The state reported in this node's heartbeats (a NodeState value). */
    state: number = sf.NodeState.Boot;
    events: NodeEvents = {};
    /** Known peers, in the order they were first heard. */
    readonly peers: Peer[] = [];
    readonly maxPeers: number;

    private readonly write: (frame: Uint8Array) => boolean;
    private readonly reader: AccumulatingReader;
    private txSeq = 0;
    private txFrames = 0;
    private txBytes = 0n;
    private rxFrames = 0;
    private rxBytes = 0n;
    private peersDropped = 0;
    private started = false;
    private startMs = 0;
    private hbCounter = 0;
    private hbNext = 0;
    // Handlers of other system messages, by SYS_MSG_ID, their capability bits, and the
    // services' timer callbacks.
    private readonly handlers = new Map<number, SystemHandler>();
    private readonly handlerCapabilities = new Map<number, number>();
    private readonly pollers: Array<(nowMs: number) => void> = [];
    /** The built-in Ping responder (conformance section 9.6); it reads no clock. */
    respondToPing = true;

    constructor(
        config: FrameProfileConfig,
        getMessageInfo: GetMessageInfo | undefined,
        write: (frame: Uint8Array) => boolean,
        options: SystemNodeOptions = {}
    ) {
        this.config = config;
        this.sysId = (options.sysId ?? 0) & 0xFF;
        this.compId = (options.compId ?? 0) & 0xFF;
        this.wireHash = (options.wireHash ?? 0) >>> 0;
        const hb = options.heartbeat;
        this.heartbeat = hb instanceof HeartbeatConfig ? hb : new HeartbeatConfig(hb ?? {});
        this.maxPeers = options.maxPeers ?? 16;
        this.write = write;
        this.reader = new AccumulatingReader(config, getMessageInfo, options.bufferSize ?? 2048, true);
    }

    // -- identity and capabilities ---------------------------------------------------------

    /** Capability bits of this node's heartbeat (set by the services it runs). */
    get capabilities(): number {
        let caps = 0;
        if (this.heartbeat.statsEvery > 0) caps |= sf.Capability.LinkStats;
        for (const [sysMsgId, handler] of this.handlers) {
            caps |= (this.handlerCapabilities.get(sysMsgId) ?? 0) | (handler.capability ?? 0);
        }
        return caps;
    }

    /** True when a message for (targetSys, targetComp) is for this node; 0 is a wildcard. */
    addressedToMe(targetSys: number, targetComp: number): boolean {
        return (targetSys === 0 || targetSys === this.sysId) &&
            (targetComp === 0 || targetComp === this.compId);
    }

    /**
     * Route system message `sysMsgId` to `handler(frame, message, tail, nowMs)` (replacing an
     * earlier handler of that id). `capability` (or a `capability` property on the handler) is
     * added to the heartbeat flags.
     */
    register(sysMsgId: number, handler: SystemHandler, capability = 0): void {
        this.handlers.set(sysMsgId, handler);
        this.handlerCapabilities.set(sysMsgId, capability);
    }

    /** Call `poller(nowMs)` from every poll, after the heartbeat. */
    addPoller(poller: (nowMs: number) => void): void {
        this.pollers.push(poller);
    }

    // -- transmit -------------------------------------------------------------------------

    private emit(frame: Uint8Array): boolean {
        if (!this.write(frame)) return false;
        this.txSeq = (this.txSeq + 1) & 0xFF;
        this.txFrames++;
        this.txBytes += BigInt(frame.length);
        return true;
    }

    /**
     * Send an application message; it shares the transmit sequence with system messages.
     * `options` override the sequence number and the sender ids of this one frame.
     * Returns false (and uses no sequence number) when write would block.
     */
    send(msg: MessageBase, options: { seq?: number; sysId?: number; compId?: number } = {}): boolean {
        const frame = encodeMessage(this.config, msg, {
            seq: options.seq ?? this.txSeq, sysId: options.sysId ?? this.sysId,
            compId: options.compId ?? this.compId,
        });
        return this.emit(frame);
    }

    /** Send a system message (an id-0 frame of the node's profile). */
    sendSystem(msg: SystemMessage, tail?: Uint8Array): boolean {
        const frame = encodeSystemMessage(this.config, msg, {
            tail, seq: this.txSeq, sysId: this.sysId, compId: this.compId,
        });
        return this.emit(frame);
    }

    // -- receive --------------------------------------------------------------------------

    /** Process received bytes; returns the application frames they completed. */
    feed(data: Uint8Array, nowMs: number): FrameMsgInfo[] {
        nowMs = nowMs >>> 0;
        this.rxBytes += BigInt(data.length);
        this.reader.addData(data);
        const frames: FrameMsgInfo[] = [];
        let frame: FrameMsgInfo | null;
        while ((frame = this.reader.tryNext()) !== null) {
            if (!frame.valid) continue;
            this.rxFrames++;
            if (frame.isSystem) {
                this.onSystem(frame, nowMs);
            } else {
                frames.push(frame);
            }
        }
        return frames;
    }

    private onSystem(frame: FrameMsgInfo, nowMs: number): void {
        if (systemMessageClass(frame.msgId) === undefined) return;
        const { message, tail } = decodeSystemMessage(frame);
        const sysId = frame.systemId ?? 0;
        const compId = frame.componentId ?? 0;
        if (frame.msgId === sf.Heartbeat._msgid) {
            this.onHeartbeat(sysId, compId, message as sf.Heartbeat, nowMs);
        } else if (frame.msgId === sf.LinkStats._msgid) {
            const peer = this.find(sysId, compId);
            if (peer !== undefined) {
                peer.lastLinkStats = message as sf.LinkStats;
                this.events.onLinkStats?.(peer, message as sf.LinkStats);
            }
        } else {
            const handler = this.handlers.get(frame.msgId);
            if (handler !== undefined) {
                handler(frame, message, tail, nowMs);
            } else if (frame.msgId === sf.Ping._msgid && this.respondToPing) {
                this.answerPing(message as sf.Ping, tail);
            }
        }
    }

    /**
     * Answer a Ping for this node with a Pong echoing its time, sequence and padding (an empty
     * tail when the padding does not fit this profile's Pong).
     */
    private answerPing(ping: sf.Ping, tail: Uint8Array): void {
        if (!this.addressedToMe(ping.targetSys, ping.targetComp)) return;
        const limit = tailLimit(this.config, sf.Pong._msgid);
        this.sendSystem(new sf.Pong({ tSendUs: ping.tSendUs, seq: ping.seq, maxTail: limit }),
            tail.length <= limit ? tail : new Uint8Array(0));
    }

    private find(sysId: number, compId: number): Peer | undefined {
        return this.peers.find((p) => p.sysId === sysId && p.compId === compId);
    }

    private mismatch(theirHash: number): boolean {
        return this.wireHash !== 0 && theirHash !== 0 && theirHash !== this.wireHash;
    }

    private onHeartbeat(sysId: number, compId: number, hb: sf.Heartbeat, nowMs: number): void {
        let peer = this.find(sysId, compId);
        if (peer === undefined) {
            if (this.peers.length >= this.maxPeers) {
                this.peersDropped++;
                return;
            }
            peer = new Peer(sysId, compId);
            this.peers.push(peer);
            SystemNode.record(peer, hb, nowMs);
            peer.up = true;
            this.events.onPeerUp?.(peer);
            if (this.mismatch(hb.wireHash)) this.events.onSchemaMismatch?.(peer, hb.wireHash);
            return;
        }
        const restart = u32Diff(hb.counter, peer.counter) < 0 || u32Diff(hb.uptimeMs, peer.uptimeMs) < 0;
        if (!restart && peer.up) {
            peer.lost = (peer.lost + Math.max(0, u32Diff(hb.counter, peer.counter) - 1)) >>> 0;
        }
        const oldState = peer.state;
        const oldHash = peer.wireHash;
        SystemNode.record(peer, hb, nowMs);
        if (restart) this.events.onRestart?.(peer);
        if (peer.state !== oldState) this.events.onStateChange?.(peer, oldState);
        if (hb.wireHash !== oldHash && this.mismatch(hb.wireHash)) {
            this.events.onSchemaMismatch?.(peer, hb.wireHash);
        }
        if (!peer.up) {
            peer.up = true;
            this.events.onPeerUp?.(peer);
        }
    }

    private static record(peer: Peer, hb: sf.Heartbeat, nowMs: number): void {
        peer.lastMs = nowMs;
        peer.counter = hb.counter;
        peer.uptimeMs = hb.uptimeMs;
        peer.intervalMs = hb.intervalMs;
        peer.state = hb.state;
        peer.wireHash = hb.wireHash;
        peer.nodeType = hb.nodeType;
        peer.flags = hb.flags;
        peer.protocolVersion = hb.protocolVersion;
    }

    // -- timers ---------------------------------------------------------------------------

    /** Run the node's timers: peer timeouts, then the heartbeat, then the services. */
    poll(nowMs: number): void {
        nowMs = nowMs >>> 0;
        const k = this.heartbeat.timeoutFactor;
        for (const peer of this.peers) {
            if (peer.up && peer.intervalMs && u32Diff(nowMs, peer.lastMs) > k * peer.intervalMs) {
                peer.up = false;
                this.events.onPeerDown?.(peer);
            }
        }
        this.pollHeartbeat(nowMs);
        for (const poller of [...this.pollers]) poller(nowMs);
    }

    private pollHeartbeat(nowMs: number): void {
        const hb = this.heartbeat;
        if (!hb.enabled) return;
        if (!this.started) {
            this.started = true;
            this.startMs = nowMs;
            this.hbNext = nowMs;
        }
        const late = u32Diff(nowMs, this.hbNext);
        if (late < 0) return;
        this.sendHeartbeat(nowMs);
        if (late >= hb.intervalMs) {
            this.hbNext = (nowMs + hb.intervalMs) >>> 0;   // no burst catch-up
        } else {
            this.hbNext = (this.hbNext + hb.intervalMs) >>> 0;
        }
    }

    private sendHeartbeat(nowMs: number): void {
        const hb = this.heartbeat;
        const counter = this.hbCounter;
        this.hbCounter = (counter + 1) >>> 0;   // a skipped heartbeat still uses its number
        this.sendSystem(new sf.Heartbeat({
            uptimeMs: (nowMs - this.startMs) >>> 0, counter, wireHash: this.wireHash,
            intervalMs: hb.intervalMs & 0xFFFF, protocolVersion: sf.PROTOCOL_VERSION,
            nodeType: hb.nodeType & 0xFF, state: this.state & 0xFF, flags: this.capabilities & 0xFF,
        }));
        if (hb.statsEvery > 0 && counter % hb.statsEvery === 0) {
            this.sendSystem(this.linkStats());
        }
    }

    /** The node's link counters as a LinkStats message. */
    linkStats(): sf.LinkStats {
        const d = this.reader.diagnostics;
        return new sf.LinkStats({
            rxBytes: this.rxBytes & U64, txBytes: this.txBytes & U64,
            rxFrames: this.rxFrames >>> 0, txFrames: this.txFrames >>> 0,
            crcFailures: d.cntCrcFailures >>> 0, syncRecoveries: d.cntSyncRecoveries >>> 0,
            seqGaps: d.cntSeqGaps >>> 0, lenErrors: d.cntLenErrors >>> 0,
        });
    }

    /** Reader diagnostics plus rx/tx and dropped-peer counters (a snapshot). */
    get diagnostics(): NodeDiagnostics {
        return {
            ...this.reader.diagnostics,
            rxBytes: this.rxBytes, rxFrames: this.rxFrames, txBytes: this.txBytes,
            txFrames: this.txFrames, peersDropped: this.peersDropped,
        };
    }
}
