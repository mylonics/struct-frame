"use strict";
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
var __createBinding = (this && this.__createBinding) || (Object.create ? (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    var desc = Object.getOwnPropertyDescriptor(m, k);
    if (!desc || ("get" in desc ? !m.__esModule : desc.writable || desc.configurable)) {
      desc = { enumerable: true, get: function() { return m[k]; } };
    }
    Object.defineProperty(o, k2, desc);
}) : (function(o, m, k, k2) {
    if (k2 === undefined) k2 = k;
    o[k2] = m[k];
}));
var __setModuleDefault = (this && this.__setModuleDefault) || (Object.create ? (function(o, v) {
    Object.defineProperty(o, "default", { enumerable: true, value: v });
}) : function(o, v) {
    o["default"] = v;
});
var __importStar = (this && this.__importStar) || (function () {
    var ownKeys = function(o) {
        ownKeys = Object.getOwnPropertyNames || function (o) {
            var ar = [];
            for (var k in o) if (Object.prototype.hasOwnProperty.call(o, k)) ar[ar.length] = k;
            return ar;
        };
        return ownKeys(o);
    };
    return function (mod) {
        if (mod && mod.__esModule) return mod;
        var result = {};
        if (mod != null) for (var k = ownKeys(mod), i = 0; i < k.length; i++) if (k[i] !== "default") __createBinding(result, mod, k[i]);
        __setModuleDefault(result, mod);
        return result;
    };
})();
Object.defineProperty(exports, "__esModule", { value: true });
exports.SystemNode = exports.HeartbeatConfig = exports.Peer = void 0;
exports.u32Diff = u32Diff;
exports.combineWireHashes = combineWireHashes;
const frame_profiles_1 = require("./frame-profiles");
const system_frames_1 = require("./system-frames");
const sf = __importStar(require("./sf-system.structframe"));
const U64 = (1n << 64n) - 1n;
/** Signed `a - b` of two u32 values (times or counters that may have wrapped). */
function u32Diff(a, b) {
    return (a - b) | 0;
}
/**
 * The wire hash of several packages together, for a node whose schema spans them: FNV-1a-32
 * over each package's WIRE_HASH as a little-endian u32, in order of package id and then name;
 * one package's combined hash is its own. The generated barrel's WIRE_HASH is this value over
 * every package generated with it.
 */
function combineWireHashes(packages) {
    if (packages.length === 1)
        return packages[0].wireHash >>> 0;
    const ordered = [...packages].sort((a, b) => ((a.packageId ?? 0) - (b.packageId ?? 0)) || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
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
class Peer {
    constructor(sysId, compId) {
        this.sysId = sysId;
        this.compId = compId;
        this.up = false;
        this.lastMs = 0;
        this.counter = 0;
        this.uptimeMs = 0;
        this.intervalMs = 0;
        this.state = 0;
        this.wireHash = 0;
        this.nodeType = 0;
        this.flags = 0;
        this.protocolVersion = 0;
        /** Heartbeats missed while the peer was up (u32). */
        this.lost = 0;
        this.lastLinkStats = null;
    }
}
exports.Peer = Peer;
/** Heartbeat service settings. `enabled` controls sending only; peers are always tracked. */
class HeartbeatConfig {
    constructor(init = {}) {
        this.enabled = false;
        /** u16. */
        this.intervalMs = 1000;
        /** u8. */
        this.nodeType = 0;
        /** LinkStats after every Nth heartbeat (0 = off). */
        this.statsEvery = 0;
        /** A peer is down after timeoutFactor x its advertised interval. */
        this.timeoutFactor = 3;
        Object.assign(this, init);
    }
}
exports.HeartbeatConfig = HeartbeatConfig;
/** A link endpoint: frame reader, transmit sequence, identity and the heartbeat service. */
class SystemNode {
    constructor(config, getMessageInfo, write, options = {}) {
        /** The state reported in this node's heartbeats (a NodeState value). */
        this.state = sf.NodeState.Boot;
        this.events = {};
        /** Known peers, in the order they were first heard. */
        this.peers = [];
        this.txSeq = 0;
        this.txFrames = 0;
        this.txBytes = 0n;
        this.rxFrames = 0;
        this.rxBytes = 0n;
        this.peersDropped = 0;
        this.started = false;
        this.startMs = 0;
        this.hbCounter = 0;
        this.hbNext = 0;
        // Handlers of other system messages, by SYS_MSG_ID, their capability bits, and the
        // services' timer callbacks.
        this.handlers = new Map();
        this.handlerCapabilities = new Map();
        this.pollers = [];
        /** The built-in Ping responder (conformance section 9.6); it reads no clock. */
        this.respondToPing = true;
        this.config = config;
        this.sysId = (options.sysId ?? 0) & 0xFF;
        this.compId = (options.compId ?? 0) & 0xFF;
        this.wireHash = (options.wireHash ?? 0) >>> 0;
        const hb = options.heartbeat;
        this.heartbeat = hb instanceof HeartbeatConfig ? hb : new HeartbeatConfig(hb ?? {});
        this.maxPeers = options.maxPeers ?? 16;
        this.write = write;
        this.reader = new frame_profiles_1.AccumulatingReader(config, getMessageInfo, options.bufferSize ?? 2048, true);
    }
    // -- identity and capabilities ---------------------------------------------------------
    /** Capability bits of this node's heartbeat (set by the services it runs). */
    get capabilities() {
        let caps = 0;
        if (this.heartbeat.statsEvery > 0)
            caps |= sf.Capability.LinkStats;
        for (const [sysMsgId, handler] of this.handlers) {
            caps |= (this.handlerCapabilities.get(sysMsgId) ?? 0) | (handler.capability ?? 0);
        }
        return caps;
    }
    /** True when a message for (targetSys, targetComp) is for this node; 0 is a wildcard. */
    addressedToMe(targetSys, targetComp) {
        return (targetSys === 0 || targetSys === this.sysId) &&
            (targetComp === 0 || targetComp === this.compId);
    }
    /**
     * Route system message `sysMsgId` to `handler(frame, message, tail, nowMs)` (replacing an
     * earlier handler of that id). `capability` (or a `capability` property on the handler) is
     * added to the heartbeat flags.
     */
    register(sysMsgId, handler, capability = 0) {
        this.handlers.set(sysMsgId, handler);
        this.handlerCapabilities.set(sysMsgId, capability);
    }
    /** Call `poller(nowMs)` from every poll, after the heartbeat. */
    addPoller(poller) {
        this.pollers.push(poller);
    }
    // -- transmit -------------------------------------------------------------------------
    emit(frame) {
        if (!this.write(frame))
            return false;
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
    send(msg, options = {}) {
        const frame = (0, frame_profiles_1.encodeMessage)(this.config, msg, {
            seq: options.seq ?? this.txSeq, sysId: options.sysId ?? this.sysId,
            compId: options.compId ?? this.compId,
        });
        return this.emit(frame);
    }
    /** Send a system message (an id-0 frame of the node's profile). */
    sendSystem(msg, tail) {
        const frame = (0, system_frames_1.encodeSystemMessage)(this.config, msg, {
            tail, seq: this.txSeq, sysId: this.sysId, compId: this.compId,
        });
        return this.emit(frame);
    }
    // -- receive --------------------------------------------------------------------------
    /** Process received bytes; returns the application frames they completed. */
    feed(data, nowMs) {
        nowMs = nowMs >>> 0;
        this.rxBytes += BigInt(data.length);
        this.reader.addData(data);
        const frames = [];
        let frame;
        while ((frame = this.reader.tryNext()) !== null) {
            if (!frame.valid)
                continue;
            this.rxFrames++;
            if (frame.isSystem) {
                this.onSystem(frame, nowMs);
            }
            else {
                frames.push(frame);
            }
        }
        return frames;
    }
    onSystem(frame, nowMs) {
        if ((0, system_frames_1.systemMessageClass)(frame.msgId) === undefined)
            return;
        const { message, tail } = (0, system_frames_1.decodeSystemMessage)(frame);
        const sysId = frame.systemId ?? 0;
        const compId = frame.componentId ?? 0;
        if (frame.msgId === sf.Heartbeat._msgid) {
            this.onHeartbeat(sysId, compId, message, nowMs);
        }
        else if (frame.msgId === sf.LinkStats._msgid) {
            const peer = this.find(sysId, compId);
            if (peer !== undefined) {
                peer.lastLinkStats = message;
                this.events.onLinkStats?.(peer, message);
            }
        }
        else {
            const handler = this.handlers.get(frame.msgId);
            if (handler !== undefined) {
                handler(frame, message, tail, nowMs);
            }
            else if (frame.msgId === sf.Ping._msgid && this.respondToPing) {
                this.answerPing(message, tail);
            }
        }
    }
    /**
     * Answer a Ping for this node with a Pong echoing its time, sequence and padding (an empty
     * tail when the padding does not fit this profile's Pong).
     */
    answerPing(ping, tail) {
        if (!this.addressedToMe(ping.targetSys, ping.targetComp))
            return;
        const limit = (0, system_frames_1.tailLimit)(this.config, sf.Pong._msgid);
        this.sendSystem(new sf.Pong({ tSendUs: ping.tSendUs, seq: ping.seq, maxTail: limit }), tail.length <= limit ? tail : new Uint8Array(0));
    }
    find(sysId, compId) {
        return this.peers.find((p) => p.sysId === sysId && p.compId === compId);
    }
    mismatch(theirHash) {
        return this.wireHash !== 0 && theirHash !== 0 && theirHash !== this.wireHash;
    }
    onHeartbeat(sysId, compId, hb, nowMs) {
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
            if (this.mismatch(hb.wireHash))
                this.events.onSchemaMismatch?.(peer, hb.wireHash);
            return;
        }
        const restart = u32Diff(hb.counter, peer.counter) < 0 || u32Diff(hb.uptimeMs, peer.uptimeMs) < 0;
        if (!restart && peer.up) {
            peer.lost = (peer.lost + Math.max(0, u32Diff(hb.counter, peer.counter) - 1)) >>> 0;
        }
        const oldState = peer.state;
        const oldHash = peer.wireHash;
        SystemNode.record(peer, hb, nowMs);
        if (restart)
            this.events.onRestart?.(peer);
        if (peer.state !== oldState)
            this.events.onStateChange?.(peer, oldState);
        if (hb.wireHash !== oldHash && this.mismatch(hb.wireHash)) {
            this.events.onSchemaMismatch?.(peer, hb.wireHash);
        }
        if (!peer.up) {
            peer.up = true;
            this.events.onPeerUp?.(peer);
        }
    }
    static record(peer, hb, nowMs) {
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
    poll(nowMs) {
        nowMs = nowMs >>> 0;
        const k = this.heartbeat.timeoutFactor;
        for (const peer of this.peers) {
            if (peer.up && peer.intervalMs && u32Diff(nowMs, peer.lastMs) > k * peer.intervalMs) {
                peer.up = false;
                this.events.onPeerDown?.(peer);
            }
        }
        this.pollHeartbeat(nowMs);
        for (const poller of [...this.pollers])
            poller(nowMs);
    }
    pollHeartbeat(nowMs) {
        const hb = this.heartbeat;
        if (!hb.enabled)
            return;
        if (!this.started) {
            this.started = true;
            this.startMs = nowMs;
            this.hbNext = nowMs;
        }
        const late = u32Diff(nowMs, this.hbNext);
        if (late < 0)
            return;
        this.sendHeartbeat(nowMs);
        if (late >= hb.intervalMs) {
            this.hbNext = (nowMs + hb.intervalMs) >>> 0; // no burst catch-up
        }
        else {
            this.hbNext = (this.hbNext + hb.intervalMs) >>> 0;
        }
    }
    sendHeartbeat(nowMs) {
        const hb = this.heartbeat;
        const counter = this.hbCounter;
        this.hbCounter = (counter + 1) >>> 0; // a skipped heartbeat still uses its number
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
    linkStats() {
        const d = this.reader.diagnostics;
        return new sf.LinkStats({
            rxBytes: this.rxBytes & U64, txBytes: this.txBytes & U64,
            rxFrames: this.rxFrames >>> 0, txFrames: this.txFrames >>> 0,
            crcFailures: d.cntCrcFailures >>> 0, syncRecoveries: d.cntSyncRecoveries >>> 0,
            seqGaps: d.cntSeqGaps >>> 0, lenErrors: d.cntLenErrors >>> 0,
        });
    }
    /** Reader diagnostics plus rx/tx and dropped-peer counters (a snapshot). */
    get diagnostics() {
        return {
            ...this.reader.diagnostics,
            rxBytes: this.rxBytes, rxFrames: this.rxFrames, txBytes: this.txBytes,
            txFrames: this.txFrames, peersDropped: this.peersDropped,
        };
    }
}
exports.SystemNode = SystemNode;
