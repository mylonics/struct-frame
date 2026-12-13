#nullable enable

using System;
using System.Collections.Generic;
using StructFrame;
using StructFrame.Framing;

// Link tests: throughput and integrity sessions between two nodes (conformance section 9.7).
//
// A session is started by an initiator (LinkTestRunner) and served by a responder
// (LinkTestResponder). Data frames are LinkTestData messages whose tail is a pseudo-random pattern
// (LinkTestPrbs) both sides can compute, so the receiving side can tell received, lost, duplicate,
// reordered and corrupted frames apart exactly (LinkTestCounter).
//
// Modes: UPLINK (the initiator sends, the responder counts and reports), DOWNLINK (the responder
// sends, the initiator counts) and ECHO (the initiator sends, the responder sends each frame back,
// the initiator counts). Everything is sans-IO: the classes run inside a SystemNode (its Poll
// drives the senders) and read time only from the node's milliseconds and, on the initiator, a
// microsecond clock callback.
namespace StructFrame.Node
{
    /// <summary>The link-test data pattern (PRBS) and the session constants.</summary>
    public static class LinkTestPrbs
    {
        /// <summary>Sequence numbers remembered below the highest one.</summary>
        public const int Window = 256;
        /// <summary>Data frames a sender writes per poll at most.</summary>
        public const int MaxBurst = 32;
        /// <summary>A responder ends a session after duration_ms + this without data.</summary>
        public const uint IdleGraceMs = 2000;

        /// <summary>The splitmix32 mixing function.</summary>
        public static uint SplitMix32(uint x)
        {
            unchecked
            {
                x += 0x9E3779B9u;
                x ^= x >> 16;
                x *= 0x85EBCA6Bu;
                x ^= x >> 13;
                x *= 0xC2B2AE35u;
                x ^= x >> 16;
                return x;
            }
        }

        /// <summary>
        /// The <paramref name="n"/>-byte pattern of data frame <paramref name="seq"/>: xorshift32
        /// seeded from (seed, testId, seq).
        /// </summary>
        public static byte[] Prbs(uint seed, byte testId, uint seq, int n)
        {
            uint x = SplitMix32(SplitMix32(seed ^ testId) ^ seq);
            if (x == 0) x = 0x9E3779B9u;
            byte[] output = new byte[n];
            for (int i = 0; i < n; i++)
            {
                x ^= x << 13;
                x ^= x >> 17;
                x ^= x << 5;
                output[i] = (byte)(x & 0xFF);
            }
            return output;
        }
    }

    /// <summary>
    /// The receiving side's counters (conformance section 9.7). Feed every data frame of the
    /// session to <see cref="Add"/>.
    /// </summary>
    public sealed class LinkTestCounter
    {
        private readonly HashSet<long> _seen = new HashSet<long>();   // sequence numbers in (Highest - Window, Highest]
        private long _missing;
        private ulong? _firstUs;
        private ulong _lastUs;

        /// <summary>Creates a counter for a session; the diagnostics are the reader's at Start.</summary>
        public LinkTestCounter(uint seed, byte testId, ushort payloadSize, uint frameCount, int crcStart = 0, int syncStart = 0)
        {
            Seed = seed;
            TestId = testId;
            PayloadSize = payloadSize;
            FrameCount = frameCount;
            CrcStart = crcStart;
            SyncStart = syncStart;
        }

        /// <summary>PRBS seed of the session.</summary>
        public uint Seed { get; }
        /// <summary>Test id of the session.</summary>
        public byte TestId { get; }
        /// <summary>Tail size of every data frame.</summary>
        public ushort PayloadSize { get; }
        /// <summary>Frames the sender sends (0 = unlimited).</summary>
        public uint FrameCount { get; }
        /// <summary>Reader CRC failures at Start.</summary>
        public int CrcStart { get; }
        /// <summary>Reader sync recoveries at Start.</summary>
        public int SyncStart { get; }
        /// <summary>Highest sequence number received (-1 before the first).</summary>
        public long Highest { get; private set; } = -1;
        /// <summary>Frames counted as received.</summary>
        public long Received { get; private set; }
        /// <summary>Frames whose tail did not match the pattern.</summary>
        public long Corrupted { get; private set; }
        /// <summary>Frames received again (or older than the window).</summary>
        public long Duplicate { get; private set; }
        /// <summary>Frames received below the highest sequence number.</summary>
        public long Reordered { get; private set; }
        /// <summary>Wire bytes of the received frames.</summary>
        public ulong BytesReceived { get; private set; }

        /// <summary>Count one data frame: its sequence number, tail, frame length and receive time.</summary>
        public void Add(uint seq, byte[] tail, int wireLen, ulong nowUs)
        {
            if (!tail.AsSpan().SequenceEqual(LinkTestPrbs.Prbs(Seed, TestId, seq, PayloadSize)))
            {
                Corrupted++;
                return;
            }
            if (seq > Highest)
            {
                _missing += seq - Highest - 1;
                Highest = seq;
                long low = (long)seq - LinkTestPrbs.Window;
                _seen.RemoveWhere(s => s <= low);
                _seen.Add(seq);
            }
            else if (seq > Highest - LinkTestPrbs.Window)
            {
                if (_seen.Contains(seq))
                {
                    Duplicate++;
                    return;
                }
                Reordered++;
                _missing--;
                _seen.Add(seq);
            }
            else
            {
                Duplicate++;   // older than the window: cannot be told apart
                return;
            }
            Received++;
            BytesReceived += (ulong)wireLen;
            _firstUs ??= nowUs;
            _lastUs = nowUs;
        }

        /// <summary>Frames lost: the gaps, plus the frames after the highest when FrameCount is set.</summary>
        public long Lost()
        {
            long lost = _missing;
            if (FrameCount != 0 && Highest + 1 < FrameCount) lost += FrameCount - (Highest + 1);
            return lost;
        }

        /// <summary>The session's report; the diagnostics are the reader's now.</summary>
        public SfSystem.LinkTestReport Report(int crcNow = 0, int syncNow = 0)
        {
            ulong span = _firstUs.HasValue ? unchecked(_lastUs - _firstUs.Value) : 0;
            return new SfSystem.LinkTestReport
            {
                BytesReceived = BytesReceived,
                FramesReceived = unchecked((uint)Received),
                FramesCorrupted = unchecked((uint)Corrupted),
                FramesLost = unchecked((uint)Lost()),
                FramesDuplicate = unchecked((uint)Duplicate),
                FramesReordered = unchecked((uint)Reordered),
                FirstToLastUs = unchecked((uint)span),
                CrcFailures = unchecked((uint)(crcNow - CrcStart)),
                SyncRecoveries = unchecked((uint)(syncNow - SyncStart)),
                TestId = TestId,
            };
        }
    }

    // Sends a session's data frames from Poll: paced at rate_hz (0 = as fast as the link accepts,
    // at most MaxBurst per poll), until frame_count frames or duration_ms (0 = unlimited). A
    // refused frame is retried on the next poll, never skipped.
    internal sealed class LinkTestDataSender
    {
        private readonly SystemNode _node;
        private readonly SfSystem.LinkTestStart _start;
        private readonly uint _startMs;
        private uint _nextSeq;

        internal LinkTestDataSender(SystemNode node, SfSystem.LinkTestStart start, uint startMs)
        {
            _node = node;
            _start = start;
            _startMs = startMs;
        }

        internal bool Done { get; private set; }

        internal int Poll(uint nowMs)
        {
            SfSystem.LinkTestStart s = _start;
            int sent = 0;
            while (!Done && sent < LinkTestPrbs.MaxBurst)
            {
                if (s.FrameCount != 0 && _nextSeq >= s.FrameCount)
                {
                    Done = true;
                    break;
                }
                if (s.DurationMs != 0 && SystemNode.U32Diff(nowMs, _startMs) >= s.DurationMs)
                {
                    Done = true;
                    break;
                }
                if (s.RateHz != 0)
                {
                    uint due = unchecked((uint)(_startMs + (ulong)_nextSeq * 1000UL / s.RateHz));
                    if (SystemNode.U32Diff(nowMs, due) < 0) break;
                }
                var data = new SfSystem.LinkTestData { Seq = _nextSeq, TestId = s.TestId };
                if (!_node.SendSystem(data, LinkTestPrbs.Prbs(s.Seed, s.TestId, _nextSeq, s.PayloadSize))) break;
                _nextSeq = unchecked(_nextSeq + 1);
                sent++;
            }
            return sent;
        }
    }

    /// <summary>
    /// Serves link-test sessions on a node (one at a time). Creating it enables it; it sets
    /// <see cref="SfSystem.Capability.LINK_TEST"/> in the node's heartbeats.
    /// </summary>
    public sealed class LinkTestResponder
    {
        private sealed class Session
        {
            internal Session(byte peerSys, byte peerComp, SfSystem.LinkTestStart start, uint lastMs)
            {
                PeerSys = peerSys;
                PeerComp = peerComp;
                Start = start;
                LastMs = lastMs;
            }

            internal byte PeerSys { get; }
            internal byte PeerComp { get; }
            internal SfSystem.LinkTestStart Start { get; }
            internal uint LastMs { get; set; }
            internal LinkTestCounter? Counter { get; set; }
            internal LinkTestDataSender? Sender { get; set; }
        }

        private readonly SystemNode _node;
        private Session? _session;

        /// <summary>Enables the responder on <paramref name="node"/>.</summary>
        public LinkTestResponder(SystemNode node)
        {
            _node = node;
            byte cap = (byte)SfSystem.Capability.LINK_TEST;
            node.Register(SfSystem.LinkTestStart.MsgId, OnStart, cap);
            node.Register(SfSystem.LinkTestData.MsgId, OnData, cap);
            node.Register(SfSystem.LinkTestStop.MsgId, OnStop, cap);
            node.AddPoller(OnPoll);
        }

        /// <summary>True while a session runs.</summary>
        public bool Active => _session != null;

        /// <summary>The last UPLINK report sent (resent when a Stop is repeated), or null.</summary>
        public SfSystem.LinkTestReport? LastReport { get; private set; }

        private void Ack(byte testId, SfSystem.LinkTestStatus status)
        {
            int limit = SystemFrames.TailLimit(_node.Config, SfSystem.LinkTestData.MsgId);
            _node.SendSystem(new SfSystem.LinkTestAck { MaxTail = (ushort)limit, TestId = testId, Status = (byte)status });
        }

        private static bool FromPeer(Session s, FrameMsgInfo frame) => frame.SysId == s.PeerSys && frame.CompId == s.PeerComp;

        private void OnStart(FrameMsgInfo frame, IStructFrameMessage message, byte[] tail, uint nowMs)
        {
            var start = (SfSystem.LinkTestStart)message;
            if (!_node.AddressedToMe(start.TargetSys, start.TargetComp)) return;
            Session? s = _session;
            if (s != null)
            {
                bool same = FromPeer(s, frame) && s.Start.Serialize().AsSpan().SequenceEqual(start.Serialize());
                Ack(start.TestId, same ? SfSystem.LinkTestStatus.OK : SfSystem.LinkTestStatus.BUSY);
                return;
            }
            int limit = SystemFrames.TailLimit(_node.Config, SfSystem.LinkTestData.MsgId);
            SfSystem.LinkTestStatus status;
            var mode = (SfSystem.LinkTestMode)start.Mode;
            if (mode != SfSystem.LinkTestMode.UPLINK && mode != SfSystem.LinkTestMode.DOWNLINK && mode != SfSystem.LinkTestMode.ECHO)
            {
                status = SfSystem.LinkTestStatus.UNSUPPORTED;
            }
            else if (start.PayloadSize > limit)
            {
                status = SfSystem.LinkTestStatus.TOO_LARGE;
            }
            else
            {
                status = SfSystem.LinkTestStatus.OK;
                NodeDiagnostics d = _node.Diagnostics;
                var session = new Session(frame.SysId, frame.CompId, start, nowMs);
                if (mode == SfSystem.LinkTestMode.UPLINK)
                {
                    session.Counter = new LinkTestCounter(start.Seed, start.TestId, start.PayloadSize, start.FrameCount,
                                                          d.CntCrcFailures, d.CntSyncRecoveries);
                }
                if (mode == SfSystem.LinkTestMode.DOWNLINK) session.Sender = new LinkTestDataSender(_node, start, nowMs);
                _session = session;
                LastReport = null;
            }
            Ack(start.TestId, status);
        }

        private void OnData(FrameMsgInfo frame, IStructFrameMessage message, byte[] tail, uint nowMs)
        {
            Session? s = _session;
            var data = (SfSystem.LinkTestData)message;
            if (s == null || data.TestId != s.Start.TestId || !FromPeer(s, frame)) return;
            s.LastMs = nowMs;
            var mode = (SfSystem.LinkTestMode)s.Start.Mode;
            if (mode == SfSystem.LinkTestMode.UPLINK)
            {
                s.Counter!.Add(data.Seq, tail, frame.FrameSize, (ulong)nowMs * 1000UL);
            }
            else if (mode == SfSystem.LinkTestMode.ECHO)
            {
                _node.SendSystem(data, tail);   // sent back unchanged; refused echoes are dropped
            }
        }

        private void OnStop(FrameMsgInfo frame, IStructFrameMessage message, byte[] tail, uint nowMs)
        {
            var stop = (SfSystem.LinkTestStop)message;
            Session? s = _session;
            if (s == null)
            {
                SfSystem.LinkTestReport? last = LastReport;
                if (last != null && last.TestId == stop.TestId) _node.SendSystem(last);
                return;
            }
            if (stop.TestId != s.Start.TestId || !FromPeer(s, frame)) return;
            if (s.Counter != null)
            {
                NodeDiagnostics d = _node.Diagnostics;
                SfSystem.LinkTestReport report = s.Counter.Report(d.CntCrcFailures, d.CntSyncRecoveries);
                LastReport = report;
                _node.SendSystem(report);
            }
            _session = null;
        }

        private void OnPoll(uint nowMs)
        {
            Session? s = _session;
            if (s == null) return;
            if (s.Sender != null && !s.Sender.Done)
            {
                if (s.Sender.Poll(nowMs) != 0) s.LastMs = nowMs;
            }
            else if (SystemNode.U32Diff(nowMs, s.LastMs) > (long)s.Start.DurationMs + LinkTestPrbs.IdleGraceMs)
            {
                _session = null;   // the initiator went away
            }
        }
    }

    /// <summary>A finished link-test session: the receiving side's report plus derived rates.</summary>
    public sealed class LinkTestResult
    {
        /// <summary>Creates a result.</summary>
        public LinkTestResult(SfSystem.LinkTestStatus status, SfSystem.LinkTestReport? report, int payloadSize = 0)
        {
            Status = status;
            Report = report;
            PayloadSize = payloadSize;
        }

        /// <summary>The responder's answer to the Start.</summary>
        public SfSystem.LinkTestStatus Status { get; }
        /// <summary>The receiving side's counts, or null when the session failed.</summary>
        public SfSystem.LinkTestReport? Report { get; }
        /// <summary>Tail size of every data frame.</summary>
        public int PayloadSize { get; }

        /// <summary>Wire bytes per second between the first and the last received frame.</summary>
        public double BytesPerS =>
            Report != null && Report.FirstToLastUs != 0 ? Report.BytesReceived * 1e6 / Report.FirstToLastUs : 0.0;

        /// <summary>Frames per second between the first and the last received frame.</summary>
        public double FramesPerS =>
            Report != null && Report.FirstToLastUs != 0 ? Report.FramesReceived * 1e6 / Report.FirstToLastUs : 0.0;

        /// <summary>Payload (PRBS) bytes per second between the first and the last received frame.</summary>
        public double GoodputBytesPerS =>
            Report != null && Report.FirstToLastUs != 0
                ? (double)Report.FramesReceived * PayloadSize * 1e6 / Report.FirstToLastUs
                : 0.0;

        /// <summary>Integrity: an OK session with no corrupted, lost or duplicate frames.</summary>
        public bool Passed =>
            Status == SfSystem.LinkTestStatus.OK && Report != null && Report.FramesCorrupted == 0
            && Report.FramesLost == 0 && Report.FramesDuplicate == 0;
    }

    /// <summary>State of a <see cref="LinkTestRunner"/>.</summary>
    public enum LinkTestState
    {
        /// <summary>Not started.</summary>
        Idle,
        /// <summary>Start sent, waiting for the Ack.</summary>
        Starting,
        /// <summary>Acked OK; data flows.</summary>
        Running,
        /// <summary>UPLINK Stop sent, waiting for the report.</summary>
        Stopping,
        /// <summary>Finished with a report.</summary>
        Done,
        /// <summary>The responder refused the Start.</summary>
        Failed,
    }

    /// <summary>
    /// Runs one link-test session against a target node ((0, 0) = any node).
    /// </summary>
    /// <remarks>
    /// <see cref="Start"/> sends LinkTestStart; once the responder acks OK the session runs (the
    /// node's Poll sends the data in UPLINK and ECHO). <see cref="Stop"/> ends it: in UPLINK the
    /// result comes with the responder's LinkTestReport, in DOWNLINK and ECHO it is counted here.
    /// </remarks>
    public sealed class LinkTestRunner
    {
        private readonly SystemNode _node;
        private readonly Func<ulong> _clockUs;
        private SfSystem.LinkTestStart? _start;
        private LinkTestDataSender? _sender;
        private LinkTestCounter? _counter;

        /// <summary>Creates a runner on <paramref name="node"/> and registers its handlers and poller.</summary>
        /// <param name="node">The node the session runs on.</param>
        /// <param name="clockUs">Microsecond clock (does not wrap) for the receive times this side counts.</param>
        /// <param name="targetSys">System id of the responder (0 = any).</param>
        /// <param name="targetComp">Component id of the responder (0 = any).</param>
        public LinkTestRunner(SystemNode node, Func<ulong> clockUs, byte targetSys = 0, byte targetComp = 0)
        {
            _node = node;
            _clockUs = clockUs;
            TargetSys = targetSys;
            TargetComp = targetComp;
            node.Register(SfSystem.LinkTestAck.MsgId, OnAck, 0);
            node.Register(SfSystem.LinkTestData.MsgId, OnData, 0);
            node.Register(SfSystem.LinkTestReport.MsgId, OnReport, 0);
            node.AddPoller(OnPoll);
        }

        /// <summary>System id of the responder (0 = any).</summary>
        public byte TargetSys { get; }
        /// <summary>Component id of the responder (0 = any).</summary>
        public byte TargetComp { get; }
        /// <summary>Where the session is.</summary>
        public LinkTestState State { get; private set; } = LinkTestState.Idle;
        /// <summary>The responder's answer to the Start (OK until an Ack says otherwise).</summary>
        public SfSystem.LinkTestStatus Status { get; private set; } = SfSystem.LinkTestStatus.OK;
        /// <summary>The responder's LinkTestData tail limit, from its Ack.</summary>
        public ushort MaxTail { get; private set; }
        /// <summary>The finished session, or null.</summary>
        public LinkTestResult? Result { get; private set; }
        /// <summary>Called when the Ack arrives: (status, max_tail).</summary>
        public Action<SfSystem.LinkTestStatus, ushort>? OnAckReceived { get; set; }
        /// <summary>Called when the session finishes (done or failed).</summary>
        public Action<LinkTestResult>? OnDone { get; set; }
        /// <summary>The frames this side counted (DOWNLINK and ECHO), or null.</summary>
        public LinkTestCounter? Counter => _counter;

        /// <summary>Send LinkTestStart (again, to retry a Start whose Ack was lost).</summary>
        public bool Start(SfSystem.LinkTestMode mode, byte testId = 1, uint seed = 1, ushort payloadSize = 64,
                          uint frameCount = 0, uint durationMs = 0, ushort rateHz = 0)
        {
            _start = new SfSystem.LinkTestStart
            {
                FrameCount = frameCount,
                DurationMs = durationMs,
                Seed = seed,
                PayloadSize = payloadSize,
                RateHz = rateHz,
                TestId = testId,
                Mode = (byte)mode,
                TargetSys = TargetSys,
                TargetComp = TargetComp,
            };
            State = LinkTestState.Starting;
            Result = null;
            return _node.SendSystem(_start);
        }

        private bool FromTarget(FrameMsgInfo frame) =>
            (TargetSys == 0 && TargetComp == 0) || (frame.SysId == TargetSys && frame.CompId == TargetComp);

        private void OnAck(FrameMsgInfo frame, IStructFrameMessage message, byte[] tail, uint nowMs)
        {
            var ack = (SfSystem.LinkTestAck)message;
            SfSystem.LinkTestStart? s = _start;
            if (State != LinkTestState.Starting || s == null || ack.TestId != s.TestId || !FromTarget(frame)) return;
            Status = (SfSystem.LinkTestStatus)ack.Status;
            MaxTail = ack.MaxTail;
            OnAckReceived?.Invoke(Status, ack.MaxTail);
            if (Status != SfSystem.LinkTestStatus.OK)
            {
                State = LinkTestState.Failed;
                Finish(null);
                return;
            }
            State = LinkTestState.Running;
            var mode = (SfSystem.LinkTestMode)s.Mode;
            if (mode == SfSystem.LinkTestMode.UPLINK || mode == SfSystem.LinkTestMode.ECHO)
            {
                _sender = new LinkTestDataSender(_node, s, nowMs);
            }
            if (mode == SfSystem.LinkTestMode.DOWNLINK || mode == SfSystem.LinkTestMode.ECHO)
            {
                NodeDiagnostics d = _node.Diagnostics;
                _counter = new LinkTestCounter(s.Seed, s.TestId, s.PayloadSize, s.FrameCount, d.CntCrcFailures, d.CntSyncRecoveries);
            }
        }

        private void OnData(FrameMsgInfo frame, IStructFrameMessage message, byte[] tail, uint nowMs)
        {
            var data = (SfSystem.LinkTestData)message;
            if (_counter != null && _start != null && (State == LinkTestState.Running || State == LinkTestState.Stopping)
                && data.TestId == _start.TestId && FromTarget(frame))
            {
                _counter.Add(data.Seq, tail, frame.FrameSize, _clockUs());
            }
        }

        private void OnReport(FrameMsgInfo frame, IStructFrameMessage message, byte[] tail, uint nowMs)
        {
            var report = (SfSystem.LinkTestReport)message;
            if (State == LinkTestState.Stopping && _start != null && _start.Mode == (byte)SfSystem.LinkTestMode.UPLINK
                && report.TestId == _start.TestId && FromTarget(frame))
            {
                Finish(report);
            }
        }

        private void OnPoll(uint nowMs)
        {
            if (State == LinkTestState.Running && _sender != null) _sender.Poll(nowMs);
        }

        /// <summary>
        /// True once every data frame this side sends went out (UPLINK, ECHO) or the side sends
        /// none (DOWNLINK).
        /// </summary>
        public bool SendingDone => _sender == null || _sender.Done;

        /// <summary>Send LinkTestStop (again, to retry). DOWNLINK and ECHO finish at once.</summary>
        public bool Stop()
        {
            SfSystem.LinkTestStart? s = _start;
            if (s == null || (State != LinkTestState.Running && State != LinkTestState.Stopping)) return false;
            bool ok = _node.SendSystem(new SfSystem.LinkTestStop { TestId = s.TestId });
            if (s.Mode == (byte)SfSystem.LinkTestMode.UPLINK)
            {
                State = LinkTestState.Stopping;
            }
            else if (State == LinkTestState.Running && _counter != null)
            {
                NodeDiagnostics d = _node.Diagnostics;
                Finish(_counter.Report(d.CntCrcFailures, d.CntSyncRecoveries));
            }
            return ok;
        }

        private void Finish(SfSystem.LinkTestReport? report)
        {
            if (report != null) State = LinkTestState.Done;
            var result = new LinkTestResult(Status, report, _start?.PayloadSize ?? 0);
            Result = result;
            OnDone?.Invoke(result);
        }
    }
}
