#nullable enable

using System;
using System.Collections.Generic;
using StructFrame;
using StructFrame.Framing;

namespace StructFrame.Node
{
    /// <summary>Statistics of a probe's round-trip times, in microseconds.</summary>
    public sealed class LatencyReport
    {
        /// <summary>Pings sent.</summary>
        public long Sent { get; set; }
        /// <summary>Pongs matched to an outstanding Ping.</summary>
        public long Received { get; set; }
        /// <summary>Pings that expired unanswered.</summary>
        public long Lost { get; set; }
        /// <summary>Pongs for a Ping that expired, was already answered or was never sent.</summary>
        public long Late { get; set; }
        /// <summary>Smallest round-trip time.</summary>
        public ulong MinUs { get; set; }
        /// <summary>Largest round-trip time.</summary>
        public ulong MaxUs { get; set; }
        /// <summary>Arithmetic mean of the round-trip times.</summary>
        public double MeanUs { get; set; }
        /// <summary>Median (nearest rank).</summary>
        public ulong P50Us { get; set; }
        /// <summary>95th percentile (nearest rank).</summary>
        public ulong P95Us { get; set; }
        /// <summary>99th percentile (nearest rank).</summary>
        public ulong P99Us { get; set; }
        /// <summary>Mean absolute difference of consecutive round-trip times in sequence order.</summary>
        public double JitterUs { get; set; }
    }

    /// <summary>
    /// Latency probe: round-trip times measured with Ping/Pong (conformance section 9.6).
    /// </summary>
    /// <remarks>
    /// Every node answers Pings (<see cref="SystemNode.RespondToPing"/>, on by default). A probe on
    /// the measuring side sends Pings carrying its own microsecond clock and turns the Pongs into
    /// round-trip times. Like the node it is sans-IO: it reads time only from the clock callback
    /// (microseconds that do not wrap) and sends through the node. (<see cref="TargetSys"/>,
    /// <see cref="TargetComp"/>) is the node that should answer; (0, 0) asks any node, and then a
    /// Pong from anyone counts.
    /// The padding bytes ride in each Ping's tail and come back in the Pong (a responder whose
    /// profile cannot carry them answers without). A Ping still unanswered after the timeout is
    /// lost at the next <see cref="Expire"/>; its Pong, should it come, counts as late, as does a
    /// Pong for a sequence number the probe never sent or already counted.
    /// <code>
    /// var probe = new LatencyProbe(node, () =&gt; NowUs(), padding: 32);
    /// probe.Send();        // repeat at your interval; feed the node as usual
    /// probe.Expire();      // count Pings that never got an answer
    /// LatencyReport r = probe.Report();
    /// </code>
    /// </remarks>
    public sealed class LatencyProbe
    {
        private readonly SystemNode _node;
        private readonly Func<ulong> _clockUs;
        private readonly byte[] _padding;
        private readonly Dictionary<uint, ulong> _outstanding = new Dictionary<uint, ulong>();
        private readonly List<(uint Seq, ulong RttUs)> _rtts = new List<(uint Seq, ulong RttUs)>();
        private uint _seq;
        private long _sent;
        private long _lost;
        private long _late;

        /// <summary>Creates a probe on <paramref name="node"/> and registers its Pong handler.</summary>
        /// <param name="node">The node the Pings go out through and the Pongs come in on.</param>
        /// <param name="clockUs">Microsecond clock (does not wrap).</param>
        /// <param name="targetSys">System id of the node that should answer (0 = any).</param>
        /// <param name="targetComp">Component id of the node that should answer (0 = any).</param>
        /// <param name="padding">Bytes of padding in each Ping's tail.</param>
        /// <param name="timeoutUs">A Ping unanswered for longer is lost at <see cref="Expire"/>.</param>
        /// <exception cref="ArgumentOutOfRangeException">The padding exceeds the Ping tail limit of the node's profile.</exception>
        public LatencyProbe(SystemNode node, Func<ulong> clockUs, byte targetSys = 0, byte targetComp = 0,
                            int padding = 0, ulong timeoutUs = 1_000_000)
        {
            int limit = SystemFrames.TailLimit(node.Config, SfSystem.Ping.MsgId);
            if (padding < 0 || padding > limit)
            {
                throw new ArgumentOutOfRangeException(nameof(padding),
                    $"padding of {padding} bytes exceeds the Ping tail limit ({limit}) of {node.Config.Name}");
            }
            _node = node;
            _clockUs = clockUs;
            TargetSys = targetSys;
            TargetComp = targetComp;
            _padding = new byte[padding];
            for (int i = 0; i < padding; i++) _padding[i] = unchecked((byte)i);
            TimeoutUs = timeoutUs;
            node.Register(SfSystem.Pong.MsgId, HandlePong);
        }

        /// <summary>System id of the node that should answer (0 = any).</summary>
        public byte TargetSys { get; }
        /// <summary>Component id of the node that should answer (0 = any).</summary>
        public byte TargetComp { get; }
        /// <summary>A Ping unanswered for longer than this is lost at <see cref="Expire"/>.</summary>
        public ulong TimeoutUs { get; set; }
        /// <summary>Called for every matched Pong: (seq, rtt in microseconds).</summary>
        public Action<uint, ulong>? OnPong { get; set; }
        /// <summary>Pings sent and not yet answered or expired.</summary>
        public int Outstanding => _outstanding.Count;

        /// <summary>Send the next Ping. Returns false (using no sequence number) when the link would block.</summary>
        public bool Send()
        {
            ulong now = _clockUs();
            var ping = new SfSystem.Ping { TSendUs = now, Seq = _seq, TargetSys = TargetSys, TargetComp = TargetComp };
            // Recorded before sending: on an in-process link the Pong can arrive inside the write.
            _outstanding[_seq] = now;
            _sent++;
            if (!_node.SendSystem(ping, _padding))
            {
                _outstanding.Remove(_seq);
                _sent--;
                return false;
            }
            _seq = unchecked(_seq + 1);
            return true;
        }

        private void HandlePong(FrameMsgInfo frame, IStructFrameMessage message, byte[] tail, uint nowMs)
        {
            if ((TargetSys != 0 || TargetComp != 0) && (frame.SysId != TargetSys || frame.CompId != TargetComp)) return;
            var pong = (SfSystem.Pong)message;
            if (!_outstanding.Remove(pong.Seq))
            {
                _late++;
                return;
            }
            ulong now = _clockUs();
            ulong rtt = now > pong.TSendUs ? now - pong.TSendUs : 0;
            _rtts.Add((pong.Seq, rtt));
            OnPong?.Invoke(pong.Seq, rtt);
        }

        /// <summary>Count Pings older than <see cref="TimeoutUs"/> as lost; returns how many were lost now.</summary>
        public int Expire()
        {
            ulong now = _clockUs();
            var old = new List<uint>();
            foreach (KeyValuePair<uint, ulong> entry in _outstanding)
            {
                // now - sent > timeout, with the clock allowed to stand still or step back.
                if (now > entry.Value && now - entry.Value > TimeoutUs) old.Add(entry.Key);
            }
            foreach (uint seq in old) _outstanding.Remove(seq);
            _lost += old.Count;
            return old.Count;
        }

        /// <summary>The statistics so far.</summary>
        public LatencyReport Report() => Summarize(_rtts, _sent, _lost, _late);

        /// <summary>
        /// Nearest rank: the value at index ceil(p/100 x n) - 1 of the ascending list (0 if empty).
        /// </summary>
        public static ulong Percentile(IReadOnlyList<ulong> sortedRtts, int p)
        {
            int n = sortedRtts.Count;
            if (n == 0) return 0;
            long rank = ((long)p * n + 99) / 100;   // ceil without floats (p >= 0)
            return sortedRtts[(int)Math.Max(rank, 1) - 1];
        }

        /// <summary>
        /// A report from (seq, rtt) pairs. Jitter is the mean absolute difference of consecutive
        /// round-trip times in sequence order.
        /// </summary>
        public static LatencyReport Summarize(IEnumerable<(uint Seq, ulong RttUs)> rttsBySeq, long sent, long lost, long late)
        {
            var pairs = new List<(uint Seq, ulong RttUs)>(rttsBySeq);
            pairs.Sort((x, y) => x.Seq != y.Seq ? x.Seq.CompareTo(y.Seq) : x.RttUs.CompareTo(y.RttUs));
            var inOrder = new List<ulong>(pairs.Count);
            foreach (var pair in pairs) inOrder.Add(pair.RttUs);
            var report = new LatencyReport { Sent = sent, Received = inOrder.Count, Lost = lost, Late = late };
            if (inOrder.Count == 0) return report;
            var ascending = new List<ulong>(inOrder);
            ascending.Sort();
            report.MinUs = ascending[0];
            report.MaxUs = ascending[ascending.Count - 1];
            ulong sum = 0;
            foreach (ulong rtt in inOrder) sum += rtt;
            report.MeanUs = (double)sum / inOrder.Count;
            report.P50Us = Percentile(ascending, 50);
            report.P95Us = Percentile(ascending, 95);
            report.P99Us = Percentile(ascending, 99);
            if (inOrder.Count > 1)
            {
                ulong diffs = 0;
                for (int i = 1; i < inOrder.Count; i++)
                {
                    ulong a = inOrder[i - 1], b = inOrder[i];
                    diffs += b > a ? b - a : a - b;
                }
                report.JitterUs = (double)diffs / (inOrder.Count - 1);
            }
            return report;
        }
    }
}
