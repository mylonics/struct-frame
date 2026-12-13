"use strict";
/**
 * Latency probe: round-trip times measured with Ping/Pong (conformance section 9.6).
 *
 * Every node answers Pings (SystemNode.respondToPing, on by default). A LatencyProbe on the
 * measuring side sends Pings carrying its own microsecond clock and turns the Pongs into
 * round-trip times. Like the node it is sans-IO: it reads time only from the `clockUs`
 * callback you give it (microseconds that do not wrap, as a number or a bigint) and sends
 * through the node.
 *
 *     const probe = new LatencyProbe(node, () => Math.floor(performance.now() * 1000), { padding: 32 });
 *     probe.send();          // repeat at your interval; feed the node as usual
 *     probe.expire();        // count Pings that never got an answer
 *     console.log(probe.report());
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
exports.LatencyProbe = void 0;
exports.usToBigInt = usToBigInt;
exports.percentile = percentile;
exports.summarize = summarize;
exports.formatFixed3 = formatFixed3;
exports.formatLatencyReport = formatLatencyReport;
const system_frames_1 = require("./system-frames");
const sf = __importStar(require("./sf-system.structframe"));
/** A clock reading as a bigint (fractions of a microsecond dropped). */
function usToBigInt(value) {
    return typeof value === 'bigint' ? value : BigInt(Math.floor(value));
}
/** Nearest rank: the value at index ceil(p/100 x n) - 1 of the ascending list (0 if empty). */
function percentile(sortedRtts, p) {
    const n = sortedRtts.length;
    if (n === 0)
        return 0;
    const rank = Math.floor((p * n + 99) / 100); // ceil without float division
    return sortedRtts[Math.max(rank, 1) - 1];
}
/**
 * A LatencyReport from [seq, rttUs] pairs. Jitter is the mean absolute difference of
 * consecutive round-trip times in sequence order.
 */
function summarize(rttsBySeq, sent, lost, late) {
    const inOrder = [...rttsBySeq].sort((a, b) => (a[0] - b[0]) || (a[1] - b[1])).map((e) => e[1]);
    const report = {
        sent, received: inOrder.length, lost, late,
        minUs: 0, maxUs: 0, meanUs: 0, p50Us: 0, p95Us: 0, p99Us: 0, jitterUs: 0,
    };
    if (inOrder.length === 0)
        return report;
    const ascending = [...inOrder].sort((a, b) => a - b);
    report.minUs = ascending[0];
    report.maxUs = ascending[ascending.length - 1];
    report.meanUs = inOrder.reduce((a, b) => a + b, 0) / inOrder.length;
    report.p50Us = percentile(ascending, 50);
    report.p95Us = percentile(ascending, 95);
    report.p99Us = percentile(ascending, 99);
    if (inOrder.length > 1) {
        let sum = 0;
        for (let i = 1; i < inOrder.length; i++)
            sum += Math.abs(inOrder[i] - inOrder[i - 1]);
        report.jitterUs = sum / (inOrder.length - 1);
    }
    return report;
}
/**
 * `value` with three decimals, rounded like C printf / Python `%.3f` (an exact tie, which
 * for a double means a multiple of 1/16, rounds to even; toFixed would round it up).
 */
function formatFixed3(value) {
    const x16 = value * 16;
    if (Number.isFinite(value) && Number.isInteger(x16) && x16 % 2 !== 0 && Math.abs(value) < 2 ** 40) {
        const neg = value < 0;
        const scaled = Math.abs(value) * 1000; // exact: odd x 62.5
        let n = Math.floor(scaled);
        if (n % 2 !== 0)
            n += 1;
        const text = `${Math.floor(n / 1000)}.${String(n % 1000).padStart(3, '0')}`;
        return neg ? '-' + text : text;
    }
    return value.toFixed(3);
}
/** The node drivers' and harnesses' `latency ...` line of a report. */
function formatLatencyReport(r) {
    return `latency ${r.sent} ${r.received} ${r.lost} ${r.late} ${r.minUs} ${r.maxUs} ` +
        `${formatFixed3(r.meanUs)} ${r.p50Us} ${r.p95Us} ${r.p99Us} ${formatFixed3(r.jitterUs)}`;
}
/**
 * Sends Pings through a node and measures the answers.
 *
 * `target` is the node that should answer; [0, 0] asks any node, and then a Pong from anyone
 * counts. `padding` bytes ride in each Ping's tail and come back in the Pong (a responder
 * whose profile cannot carry them answers without). A Ping still unanswered after
 * `timeoutUs` is lost at the next expire; its Pong, should it come, counts as late, as does a
 * Pong for a sequence number the probe never sent or already counted.
 */
class LatencyProbe {
    constructor(node, clockUs, options = {}) {
        /** Called for each matched Pong with (seq, rttUs). */
        this.onPong = null;
        this.seq = 0;
        this.outstandingPings = new Map();
        this.rtts = [];
        this.sent = 0;
        this.lost = 0;
        this.late = 0;
        const padding = options.padding ?? 0;
        const limit = (0, system_frames_1.tailLimit)(node.config, sf.Ping._msgid);
        if (padding > limit) {
            throw new RangeError(`padding of ${padding} bytes exceeds the Ping tail limit (${limit}) ` +
                `of ${node.config.name}`);
        }
        this.node = node;
        this.clockUs = clockUs;
        this.target = options.target ?? [0, 0];
        this.padding = new Uint8Array(padding);
        for (let i = 0; i < padding; i++)
            this.padding[i] = i & 0xFF;
        this.timeoutUs = BigInt(options.timeoutUs ?? 1000000);
        node.register(sf.Pong._msgid, (frame, message) => this.handlePong(frame, message));
    }
    /** Send the next Ping. Returns false (using no sequence number) when the link would block. */
    send() {
        const now = usToBigInt(this.clockUs());
        const seq = this.seq;
        const ping = new sf.Ping({ tSendUs: now, seq, targetSys: this.target[0], targetComp: this.target[1] });
        // Recorded before sending: on an in-process link the Pong can arrive inside the write.
        this.outstandingPings.set(seq, now);
        this.sent++;
        if (!this.node.sendSystem(ping, this.padding)) {
            this.outstandingPings.delete(seq);
            this.sent--;
            return false;
        }
        this.seq = (seq + 1) >>> 0;
        return true;
    }
    handlePong(frame, message) {
        const pong = message;
        const [tsys, tcomp] = this.target;
        if ((tsys !== 0 || tcomp !== 0) &&
            ((frame.systemId ?? 0) !== tsys || (frame.componentId ?? 0) !== tcomp)) {
            return;
        }
        if (!this.outstandingPings.has(pong.seq)) {
            this.late++;
            return;
        }
        this.outstandingPings.delete(pong.seq);
        const diff = usToBigInt(this.clockUs()) - pong.tSendUs;
        const rtt = diff > 0n ? Number(diff) : 0;
        this.rtts.push([pong.seq, rtt]);
        this.onPong?.(pong.seq, rtt);
    }
    /** Count Pings older than timeoutUs as lost; returns how many were lost now. */
    expire() {
        const now = usToBigInt(this.clockUs());
        const old = [];
        for (const [seq, t] of this.outstandingPings) {
            if (now - t > this.timeoutUs)
                old.push(seq);
        }
        for (const seq of old)
            this.outstandingPings.delete(seq);
        this.lost += old.length;
        return old.length;
    }
    /** Pings sent and neither answered nor expired yet. */
    get outstanding() {
        return this.outstandingPings.size;
    }
    report() {
        return summarize(this.rtts, this.sent, this.lost, this.late);
    }
}
exports.LatencyProbe = LatencyProbe;
