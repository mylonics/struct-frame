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

import type { FrameMsgInfo } from './frame-base';
import { tailLimit } from './system-frames';
import type { SystemMessage } from './system-frames';
import type { SystemNode } from './system-node';
import * as sf from './sf-system.structframe';

/** A microsecond clock that does not wrap (a number or a bigint). */
export type ClockUs = () => number | bigint;

/** A clock reading as a bigint (fractions of a microsecond dropped). */
export function usToBigInt(value: number | bigint): bigint {
    return typeof value === 'bigint' ? value : BigInt(Math.floor(value));
}

/** Statistics of a probe's round-trip times, in microseconds. */
export interface LatencyReport {
    sent: number;
    received: number;
    lost: number;
    late: number;
    minUs: number;
    maxUs: number;
    meanUs: number;
    p50Us: number;
    p95Us: number;
    p99Us: number;
    jitterUs: number;
}

/** Nearest rank: the value at index ceil(p/100 x n) - 1 of the ascending list (0 if empty). */
export function percentile(sortedRtts: readonly number[], p: number): number {
    const n = sortedRtts.length;
    if (n === 0) return 0;
    const rank = Math.floor((p * n + 99) / 100);       // ceil without float division
    return sortedRtts[Math.max(rank, 1) - 1];
}

/**
 * A LatencyReport from [seq, rttUs] pairs. Jitter is the mean absolute difference of
 * consecutive round-trip times in sequence order.
 */
export function summarize(rttsBySeq: ReadonlyArray<readonly [number, number]>, sent: number,
                          lost: number, late: number): LatencyReport {
    const inOrder = [...rttsBySeq].sort((a, b) => (a[0] - b[0]) || (a[1] - b[1])).map((e) => e[1]);
    const report: LatencyReport = {
        sent, received: inOrder.length, lost, late,
        minUs: 0, maxUs: 0, meanUs: 0, p50Us: 0, p95Us: 0, p99Us: 0, jitterUs: 0,
    };
    if (inOrder.length === 0) return report;
    const ascending = [...inOrder].sort((a, b) => a - b);
    report.minUs = ascending[0];
    report.maxUs = ascending[ascending.length - 1];
    report.meanUs = inOrder.reduce((a, b) => a + b, 0) / inOrder.length;
    report.p50Us = percentile(ascending, 50);
    report.p95Us = percentile(ascending, 95);
    report.p99Us = percentile(ascending, 99);
    if (inOrder.length > 1) {
        let sum = 0;
        for (let i = 1; i < inOrder.length; i++) sum += Math.abs(inOrder[i] - inOrder[i - 1]);
        report.jitterUs = sum / (inOrder.length - 1);
    }
    return report;
}

/**
 * `value` with three decimals, rounded like C printf / Python `%.3f` (an exact tie, which
 * for a double means a multiple of 1/16, rounds to even; toFixed would round it up).
 */
export function formatFixed3(value: number): string {
    const x16 = value * 16;
    if (Number.isFinite(value) && Number.isInteger(x16) && x16 % 2 !== 0 && Math.abs(value) < 2 ** 40) {
        const neg = value < 0;
        const scaled = Math.abs(value) * 1000;              // exact: odd x 62.5
        let n = Math.floor(scaled);
        if (n % 2 !== 0) n += 1;
        const text = `${Math.floor(n / 1000)}.${String(n % 1000).padStart(3, '0')}`;
        return neg ? '-' + text : text;
    }
    return value.toFixed(3);
}

/** The node drivers' and harnesses' `latency ...` line of a report. */
export function formatLatencyReport(r: LatencyReport): string {
    return `latency ${r.sent} ${r.received} ${r.lost} ${r.late} ${r.minUs} ${r.maxUs} ` +
        `${formatFixed3(r.meanUs)} ${r.p50Us} ${r.p95Us} ${r.p99Us} ${formatFixed3(r.jitterUs)}`;
}

export interface LatencyProbeOptions {
    /** [sys, comp] of the node that should answer; [0, 0] (the default) asks any node. */
    target?: readonly [number, number];
    /** Bytes of padding in each Ping's tail (echoed in the Pong when it fits). */
    padding?: number;
    /** A Ping unanswered for longer than this is lost at the next expire (default 1 s). */
    timeoutUs?: number;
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
export class LatencyProbe {
    readonly node: SystemNode;
    readonly clockUs: ClockUs;
    readonly target: readonly [number, number];
    readonly padding: Uint8Array;
    readonly timeoutUs: bigint;
    /** Called for each matched Pong with (seq, rttUs). */
    onPong: ((seq: number, rttUs: number) => void) | null = null;

    private seq = 0;
    private readonly outstandingPings = new Map<number, bigint>();
    private readonly rtts: Array<[number, number]> = [];
    private sent = 0;
    private lost = 0;
    private late = 0;

    constructor(node: SystemNode, clockUs: ClockUs, options: LatencyProbeOptions = {}) {
        const padding = options.padding ?? 0;
        const limit = tailLimit(node.config, sf.Ping._msgid);
        if (padding > limit) {
            throw new RangeError(`padding of ${padding} bytes exceeds the Ping tail limit (${limit}) ` +
                `of ${node.config.name}`);
        }
        this.node = node;
        this.clockUs = clockUs;
        this.target = options.target ?? [0, 0];
        this.padding = new Uint8Array(padding);
        for (let i = 0; i < padding; i++) this.padding[i] = i & 0xFF;
        this.timeoutUs = BigInt(options.timeoutUs ?? 1_000_000);
        node.register(sf.Pong._msgid, (frame, message) => this.handlePong(frame, message));
    }

    /** Send the next Ping. Returns false (using no sequence number) when the link would block. */
    send(): boolean {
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

    private handlePong(frame: FrameMsgInfo, message: SystemMessage): void {
        const pong = message as sf.Pong;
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
    expire(): number {
        const now = usToBigInt(this.clockUs());
        const old: number[] = [];
        for (const [seq, t] of this.outstandingPings) {
            if (now - t > this.timeoutUs) old.push(seq);
        }
        for (const seq of old) this.outstandingPings.delete(seq);
        this.lost += old.length;
        return old.length;
    }

    /** Pings sent and neither answered nor expired yet. */
    get outstanding(): number {
        return this.outstandingPings.size;
    }

    report(): LatencyReport {
        return summarize(this.rtts, this.sent, this.lost, this.late);
    }
}
