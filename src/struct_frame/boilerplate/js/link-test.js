"use strict";
/**
 * Link tests: throughput and integrity sessions between two nodes (conformance section 9.7).
 *
 * A session is started by an initiator (LinkTestRunner) and served by a responder
 * (LinkTestResponder). Data frames are LinkTestData messages whose tail is a pseudo-random
 * pattern (prbs) both sides can compute, so the receiving side can tell received, lost,
 * duplicate, reordered and corrupted frames apart exactly (LinkTestCounter).
 *
 * Modes: UPLINK (the initiator sends, the responder counts and reports), DOWNLINK (the
 * responder sends, the initiator counts) and ECHO (the initiator sends, the responder sends
 * each frame back, the initiator counts). Everything is sans-IO: the classes run inside a
 * SystemNode (its poll drives the senders) and read time only from the node's milliseconds
 * and, on the initiator, a `clockUs` callback.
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
exports.LinkTestRunner = exports.LinkTestResult = exports.LinkTestResponder = exports.LinkTestCounter = exports.LINK_TEST_IDLE_GRACE_MS = exports.LINK_TEST_MAX_BURST = exports.LINK_TEST_WINDOW = void 0;
exports.splitmix32 = splitmix32;
exports.prbs = prbs;
const latency_1 = require("./latency");
const system_frames_1 = require("./system-frames");
const system_node_1 = require("./system-node");
const sf = __importStar(require("./sf-system.structframe"));
/** Sequence numbers remembered below the highest one. */
exports.LINK_TEST_WINDOW = 256;
/** Data frames a sender writes per poll at most. */
exports.LINK_TEST_MAX_BURST = 32;
/** A responder ends a session after durationMs + this without data. */
exports.LINK_TEST_IDLE_GRACE_MS = 2000;
const Mode = sf.LinkTestMode;
const Status = sf.LinkTestStatus;
// --------------------------------------------------------------------------- PRBS
function splitmix32(x) {
    x = (x + 0x9E3779B9) >>> 0;
    x = (x ^ (x >>> 16)) >>> 0;
    x = Math.imul(x, 0x85EBCA6B) >>> 0;
    x = (x ^ (x >>> 13)) >>> 0;
    x = Math.imul(x, 0xC2B2AE35) >>> 0;
    x = (x ^ (x >>> 16)) >>> 0;
    return x;
}
/** The `n`-byte pattern of data frame `seq`: xorshift32 seeded from (seed, testId, seq). */
function prbs(seed, testId, seq, n) {
    let x = (splitmix32((splitmix32((seed ^ testId) >>> 0) ^ seq) >>> 0)) || 0x9E3779B9;
    const out = new Uint8Array(n);
    for (let i = 0; i < n; i++) {
        x = (x ^ (x << 13)) >>> 0;
        x = (x ^ (x >>> 17)) >>> 0;
        x = (x ^ (x << 5)) >>> 0;
        out[i] = x & 0xFF;
    }
    return out;
}
function sameBytes(a, b) {
    if (a.length !== b.length)
        return false;
    for (let i = 0; i < a.length; i++)
        if (a[i] !== b[i])
            return false;
    return true;
}
// --------------------------------------------------------------------------- counting
/** The receiving side's counters (section 9.7). Feed every data frame of the session to add. */
class LinkTestCounter {
    constructor(seed, testId, payloadSize, frameCount, crcStart = 0, syncStart = 0) {
        this.seed = seed;
        this.testId = testId;
        this.payloadSize = payloadSize;
        this.frameCount = frameCount;
        this.crcStart = crcStart;
        this.syncStart = syncStart;
        this.highest = -1;
        this.missing = 0;
        this.received = 0;
        this.corrupted = 0;
        this.duplicate = 0;
        this.reordered = 0;
        this.bytesReceived = 0;
        this.firstUs = null;
        this.lastUs = 0n;
        // Sequence numbers in (highest - WINDOW, highest].
        this.seen = new Set();
    }
    add(seq, tail, wireLen, nowUs) {
        if (!sameBytes(tail, prbs(this.seed, this.testId, seq, this.payloadSize))) {
            this.corrupted++;
            return;
        }
        if (seq > this.highest) {
            this.missing += seq - this.highest - 1;
            this.highest = seq;
            const low = seq - exports.LINK_TEST_WINDOW;
            for (const s of this.seen)
                if (s <= low)
                    this.seen.delete(s);
            this.seen.add(seq);
        }
        else if (seq > this.highest - exports.LINK_TEST_WINDOW) {
            if (this.seen.has(seq)) {
                this.duplicate++;
                return;
            }
            this.reordered++;
            this.missing--;
            this.seen.add(seq);
        }
        else {
            this.duplicate++; // older than the window: cannot be told apart
            return;
        }
        this.received++;
        this.bytesReceived += wireLen;
        const now = (0, latency_1.usToBigInt)(nowUs);
        if (this.firstUs === null)
            this.firstUs = now;
        this.lastUs = now;
    }
    lost() {
        let lost = this.missing;
        if (this.frameCount && this.highest + 1 < this.frameCount)
            lost += this.frameCount - (this.highest + 1);
        return lost;
    }
    report(crcNow = 0, syncNow = 0) {
        const span = this.firstUs !== null ? this.lastUs - this.firstUs : 0n;
        return new sf.LinkTestReport({
            bytesReceived: BigInt(this.bytesReceived), framesReceived: this.received >>> 0,
            framesCorrupted: this.corrupted >>> 0, framesLost: this.lost() >>> 0,
            framesDuplicate: this.duplicate >>> 0, framesReordered: this.reordered >>> 0,
            firstToLastUs: Number(BigInt.asUintN(32, span)),
            crcFailures: (crcNow - this.crcStart) >>> 0,
            syncRecoveries: (syncNow - this.syncStart) >>> 0, testId: this.testId,
        });
    }
}
exports.LinkTestCounter = LinkTestCounter;
// --------------------------------------------------------------------------- sending
/**
 * Sends a session's data frames from poll: paced at rateHz (0 = as fast as the link accepts,
 * at most LINK_TEST_MAX_BURST per poll), until frameCount frames or durationMs (0 =
 * unlimited). A refused frame is retried on the next poll, never skipped.
 */
class DataSender {
    constructor(node, start, startMs) {
        this.node = node;
        this.start = start;
        this.startMs = startMs;
        this.nextSeq = 0;
        this.done = false;
    }
    poll(nowMs) {
        const s = this.start;
        let sent = 0;
        while (!this.done && sent < exports.LINK_TEST_MAX_BURST) {
            if (s.frameCount && this.nextSeq >= s.frameCount) {
                this.done = true;
                break;
            }
            if (s.durationMs && (0, system_node_1.u32Diff)(nowMs, this.startMs) >= s.durationMs) {
                this.done = true;
                break;
            }
            if (s.rateHz) {
                const due = (this.startMs + Math.floor(this.nextSeq * 1000 / s.rateHz)) >>> 0;
                if ((0, system_node_1.u32Diff)(nowMs, due) < 0)
                    break;
            }
            const data = new sf.LinkTestData({ seq: this.nextSeq, testId: s.testId });
            if (!this.node.sendSystem(data, prbs(s.seed, s.testId, this.nextSeq, s.payloadSize)))
                break;
            this.nextSeq = (this.nextSeq + 1) >>> 0;
            sent++;
        }
        return sent;
    }
}
function snapshot(node) {
    const d = node.diagnostics;
    return [d.cntCrcFailures, d.cntSyncRecoveries];
}
function sender(frame) {
    return [frame.systemId ?? 0, frame.componentId ?? 0];
}
/**
 * Serves link-test sessions on a node (one at a time). Enable it with
 * `new LinkTestResponder(node)`; it sets Capability.LinkTest in the node's heartbeats.
 */
class LinkTestResponder {
    constructor(node) {
        this.node = node;
        this.session = null;
        /** Resent when a Stop is repeated. */
        this.lastReport = null;
        const cap = sf.Capability.LinkTest;
        node.register(sf.LinkTestStart._msgid, (f, m, _t, now) => this.onStart(f, m, now), cap);
        node.register(sf.LinkTestData._msgid, (f, m, t, now) => this.onData(f, m, t, now), cap);
        node.register(sf.LinkTestStop._msgid, (f, m) => this.onStop(f, m), cap);
        node.addPoller((now) => this.poll(now));
    }
    /** True while a session runs. */
    get busy() {
        return this.session !== null;
    }
    ack(testId, status) {
        const limit = (0, system_frames_1.tailLimit)(this.node.config, sf.LinkTestData._msgid);
        this.node.sendSystem(new sf.LinkTestAck({ maxTail: limit, testId, status }));
    }
    onStart(frame, start, nowMs) {
        if (!this.node.addressedToMe(start.targetSys, start.targetComp))
            return;
        const peer = sender(frame);
        const s = this.session;
        if (s !== null) {
            const same = s.peer[0] === peer[0] && s.peer[1] === peer[1] &&
                sameBytes(s.start.serialize(), start.serialize());
            this.ack(start.testId, same ? Status.Ok : Status.Busy);
            return;
        }
        const limit = (0, system_frames_1.tailLimit)(this.node.config, sf.LinkTestData._msgid);
        let status;
        if (start.mode !== Mode.Uplink && start.mode !== Mode.Downlink && start.mode !== Mode.Echo) {
            status = Status.Unsupported;
        }
        else if (start.payloadSize > limit) {
            status = Status.TooLarge;
        }
        else {
            status = Status.Ok;
            const [crc, sync] = snapshot(this.node);
            this.session = {
                peer, start, lastMs: nowMs,
                counter: start.mode === Mode.Uplink
                    ? new LinkTestCounter(start.seed, start.testId, start.payloadSize, start.frameCount, crc, sync)
                    : null,
                sender: start.mode === Mode.Downlink ? new DataSender(this.node, start, nowMs) : null,
            };
            this.lastReport = null;
        }
        this.ack(start.testId, status);
    }
    onData(frame, data, tail, nowMs) {
        const s = this.session;
        const [sys, comp] = sender(frame);
        if (s === null || data.testId !== s.start.testId || sys !== s.peer[0] || comp !== s.peer[1])
            return;
        s.lastMs = nowMs;
        if (s.start.mode === Mode.Uplink) {
            s.counter.add(data.seq, tail, frame.frameSize ?? 0, nowMs * 1000);
        }
        else if (s.start.mode === Mode.Echo) {
            this.node.sendSystem(data, tail); // sent back unchanged; refused echoes are dropped
        }
    }
    onStop(frame, stop) {
        const s = this.session;
        if (s === null) {
            if (this.lastReport !== null && this.lastReport.testId === stop.testId) {
                this.node.sendSystem(this.lastReport);
            }
            return;
        }
        const [sys, comp] = sender(frame);
        if (stop.testId !== s.start.testId || sys !== s.peer[0] || comp !== s.peer[1])
            return;
        if (s.counter !== null) {
            this.lastReport = s.counter.report(...snapshot(this.node));
            this.node.sendSystem(this.lastReport);
        }
        this.session = null;
    }
    poll(nowMs) {
        const s = this.session;
        if (s === null)
            return;
        if (s.sender !== null && !s.sender.done) {
            if (s.sender.poll(nowMs))
                s.lastMs = nowMs;
        }
        else if ((0, system_node_1.u32Diff)(nowMs, s.lastMs) > s.start.durationMs + exports.LINK_TEST_IDLE_GRACE_MS) {
            this.session = null; // the initiator went away
        }
    }
}
exports.LinkTestResponder = LinkTestResponder;
// --------------------------------------------------------------------------- initiator
/** A finished session: the receiving side's report plus derived rates. */
class LinkTestResult {
    constructor(status, report, payloadSize = 0) {
        this.status = status;
        this.report = report;
        this.payloadSize = payloadSize;
    }
    get bytesPerS() {
        const r = this.report;
        return r && r.firstToLastUs ? Number(r.bytesReceived) * 1e6 / r.firstToLastUs : 0;
    }
    get framesPerS() {
        const r = this.report;
        return r && r.firstToLastUs ? r.framesReceived * 1e6 / r.firstToLastUs : 0;
    }
    get goodputBytesPerS() {
        const r = this.report;
        return r && r.firstToLastUs ? r.framesReceived * this.payloadSize * 1e6 / r.firstToLastUs : 0;
    }
    /** Integrity: no corrupted, lost or duplicate frames. */
    get passed() {
        const r = this.report;
        return this.status === Status.Ok && r !== null && r.framesCorrupted === 0 &&
            r.framesLost === 0 && r.framesDuplicate === 0;
    }
}
exports.LinkTestResult = LinkTestResult;
/**
 * Runs one link-test session against `target` ([sys, comp]; [0, 0] = any node).
 *
 * start sends LinkTestStart; once the responder acks OK the session runs (the node's poll
 * sends the data in UPLINK and ECHO). stop ends it: in UPLINK the result comes with the
 * responder's LinkTestReport, in DOWNLINK and ECHO it is counted here. `state` is one of
 * idle, starting, running, stopping, done, failed.
 */
class LinkTestRunner {
    constructor(node, clockUs, target = [0, 0]) {
        this.node = node;
        this.clockUs = clockUs;
        this.target = target;
        this.state = 'idle';
        this.status = Status.Ok;
        this.maxTail = 0;
        this.result = null;
        /** Called with (status, maxTail) when the responder acks. */
        this.onAck = null;
        this.onDone = null;
        this.startMsg = null;
        this.sender = null;
        this._counter = null;
        node.register(sf.LinkTestAck._msgid, (f, m, _t, now) => this.onAckFrame(f, m, now));
        node.register(sf.LinkTestData._msgid, (f, m, t) => this.onData(f, m, t));
        node.register(sf.LinkTestReport._msgid, (f, m) => this.onReport(f, m));
        node.addPoller((now) => this.poll(now));
    }
    /** The counter of a DOWNLINK or ECHO session (null before the Ack and in UPLINK). */
    get counter() {
        return this._counter;
    }
    /** Send LinkTestStart (again, to retry a Start whose Ack was lost). */
    start(mode, options = {}) {
        this.startMsg = new sf.LinkTestStart({
            frameCount: options.frameCount ?? 0, durationMs: options.durationMs ?? 0,
            seed: options.seed ?? 1, payloadSize: options.payloadSize ?? 64, rateHz: options.rateHz ?? 0,
            testId: options.testId ?? 1, mode, targetSys: this.target[0], targetComp: this.target[1],
        });
        this.state = 'starting';
        this.result = null;
        return this.node.sendSystem(this.startMsg);
    }
    fromTarget(frame) {
        const [tsys, tcomp] = this.target;
        if (tsys === 0 && tcomp === 0)
            return true;
        const [sys, comp] = sender(frame);
        return sys === tsys && comp === tcomp;
    }
    onAckFrame(frame, ack, nowMs) {
        if (this.state !== 'starting' || ack.testId !== this.startMsg.testId || !this.fromTarget(frame))
            return;
        this.status = ack.status;
        this.maxTail = ack.maxTail;
        this.onAck?.(ack.status, ack.maxTail);
        if (ack.status !== Status.Ok) {
            this.state = 'failed';
            this.finish(null);
            return;
        }
        this.state = 'running';
        const s = this.startMsg;
        if (s.mode === Mode.Uplink || s.mode === Mode.Echo) {
            this.sender = new DataSender(this.node, s, nowMs);
        }
        if (s.mode === Mode.Downlink || s.mode === Mode.Echo) {
            const [crc, sync] = snapshot(this.node);
            this._counter = new LinkTestCounter(s.seed, s.testId, s.payloadSize, s.frameCount, crc, sync);
        }
    }
    onData(frame, data, tail) {
        if (this._counter !== null && (this.state === 'running' || this.state === 'stopping') &&
            data.testId === this.startMsg.testId && this.fromTarget(frame)) {
            this._counter.add(data.seq, tail, frame.frameSize ?? 0, this.clockUs());
        }
    }
    onReport(frame, report) {
        if (this.state === 'stopping' && this.startMsg.mode === Mode.Uplink &&
            report.testId === this.startMsg.testId && this.fromTarget(frame)) {
            this.finish(report);
        }
    }
    poll(nowMs) {
        if (this.state === 'running' && this.sender !== null)
            this.sender.poll(nowMs);
    }
    /**
     * True once every data frame this side sends went out (UPLINK, ECHO) or the side sends
     * none (DOWNLINK).
     */
    get sendingDone() {
        return this.sender === null || this.sender.done;
    }
    /** Send LinkTestStop (again, to retry). DOWNLINK and ECHO finish at once. */
    stop() {
        if (this.startMsg === null || (this.state !== 'running' && this.state !== 'stopping'))
            return false;
        const ok = this.node.sendSystem(new sf.LinkTestStop({ testId: this.startMsg.testId }));
        if (this.startMsg.mode === Mode.Uplink) {
            this.state = 'stopping';
        }
        else if (this.state === 'running') {
            this.finish(this._counter.report(...snapshot(this.node)));
        }
        return ok;
    }
    finish(report) {
        if (report !== null)
            this.state = 'done';
        this.result = new LinkTestResult(this.status, report, this.startMsg ? this.startMsg.payloadSize : 0);
        this.onDone?.(this.result);
    }
}
exports.LinkTestRunner = LinkTestRunner;
