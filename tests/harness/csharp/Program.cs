// C# node harness: NodeHarness <sys> <comp> <interval_ms> [k] [mode ...]
// Runs a SystemNode on the Network profile with heartbeats enabled over binary stdin/stdout,
// using the real monotonic clock, and prints its events on stderr (one line each, the node
// driver's "event ..." format, tests/node/README.md). Used by tests/harness/relay.py.
//
// Modes (after k), as in tests/harness/py/sf_node_harness.py:
//   none: answer Pings (always on) and serve link tests (LinkTestResponder).
//   latency <count> <target_sys> <target_comp> [padding]: once the target is up, send count
//     Pings 10 ms apart, wait 500 ms, expire, print the "latency ..." line and exit.
//   linktest <mode> <frames> <payload> <target_sys> <target_comp>: once the target is up, run one
//     link-test session (UPLINK 0, DOWNLINK 1, ECHO 2; rate unlimited), stop 300 ms after the
//     sending side is done, print the "event linktest_done ..." line and exit.
using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using StructFrame.Node;
using StructFrame.Profiles;

internal static class Program
{
    private static int Main(string[] args)
    {
        if (args.Length < 3) return 64;
        byte sysId = byte.Parse(args[0], CultureInfo.InvariantCulture);
        byte compId = byte.Parse(args[1], CultureInfo.InvariantCulture);
        ushort interval = ushort.Parse(args[2], CultureInfo.InvariantCulture);
        uint k = args.Length > 3 ? uint.Parse(args[3], CultureInfo.InvariantCulture) : 3;
        string[] mode = args.Length > 4 ? args[4..] : Array.Empty<string>();

        Stream stdin = Console.OpenStandardInput();
        Stream stdout = Console.OpenStandardOutput();
        var err = new StreamWriter(Console.OpenStandardError(), new UTF8Encoding(false)) { AutoFlush = true, NewLine = "\n" };

        bool Write(byte[] frame)
        {
            try
            {
                stdout.Write(frame, 0, frame.Length);
                stdout.Flush();
                return true;
            }
            catch (IOException)
            {
                return false;
            }
            catch (ObjectDisposedException)
            {
                return false;
            }
        }

        void Event(string text) => err.WriteLine(text);

        var hb = new HeartbeatConfig { Enabled = true, IntervalMs = interval, TimeoutFactor = k };
        var node = new SystemNode(Profiles.Network, null, Write, sysId: sysId, compId: compId, heartbeat: hb);
        node.State = StructFrame.SfSystem.NodeState.ACTIVE;
        NodeEvents e = node.Events;
        e.OnPeerUp = p => Event(FormattableString.Invariant($"event peer_up {p.SysId} {p.CompId}"));
        e.OnPeerDown = p => Event(FormattableString.Invariant($"event peer_down {p.SysId} {p.CompId}"));
        e.OnRestart = p => Event(FormattableString.Invariant($"event restart {p.SysId} {p.CompId} {p.Counter} {p.UptimeMs}"));
        e.OnStateChange = (p, old) =>
            Event(FormattableString.Invariant($"event state_change {p.SysId} {p.CompId} {old} {p.State}"));
        e.OnSchemaMismatch = (p, h) => Event(FormattableString.Invariant($"event schema_mismatch {p.SysId} {p.CompId} ") +
                                             "0x" + h.ToString("x8", CultureInfo.InvariantCulture));

        object gate = new object();
        var done = new ManualResetEventSlim(false);
        Stopwatch clock = Stopwatch.StartNew();
        uint NowMs() => unchecked((uint)clock.ElapsedMilliseconds);
        ulong NowUs() => (ulong)(clock.Elapsed.Ticks / 10);   // TimeSpan ticks are 100 ns

        var reader = new Thread(() =>
        {
            byte[] buf = new byte[4096];
            try
            {
                while (true)
                {
                    int n = stdin.Read(buf, 0, buf.Length);
                    if (n <= 0) break;
                    lock (gate)
                    {
                        node.Feed(buf, 0, n, NowMs());
                    }
                }
            }
            catch (IOException)
            {
            }
            done.Set();
        })
        { IsBackground = true };
        bool TargetUp(byte tsys, byte tcomp)
        {
            foreach (Peer p in node.Peers)
            {
                if (p.SysId == tsys && p.CompId == tcomp && p.Up) return true;
            }
            return false;
        }

        void Step()
        {
            lock (gate)
            {
                node.Poll(NowMs());
            }
            done.Wait(2);
        }

        bool WaitFor(Func<bool> cond, double seconds)
        {
            var end = Stopwatch.StartNew();
            while (!done.IsSet && end.Elapsed.TotalSeconds < seconds)
            {
                lock (gate)
                {
                    if (cond()) return true;
                }
                Step();
            }
            return false;
        }

        if (mode.Length == 0) _ = new LinkTestResponder(node);
        reader.Start();
        Event("ready");

        if (mode.Length > 0 && mode[0] == "latency")
        {
            int count = int.Parse(mode[1], CultureInfo.InvariantCulture);
            byte tsys = byte.Parse(mode[2], CultureInfo.InvariantCulture);
            byte tcomp = byte.Parse(mode[3], CultureInfo.InvariantCulture);
            int padding = mode.Length > 4 ? int.Parse(mode[4], CultureInfo.InvariantCulture) : 0;
            LatencyProbe probe;
            lock (gate)
            {
                probe = new LatencyProbe(node, NowUs, tsys, tcomp, padding, 400_000);
            }
            if (!WaitFor(() => TargetUp(tsys, tcomp), 10))
            {
                Event("error target not up");
                return 2;
            }
            for (int i = 0; i < count; i++)
            {
                lock (gate)
                {
                    probe.Send();
                }
                WaitFor(() => false, 0.01);
            }
            WaitFor(() => probe.Outstanding == 0, 0.5);
            LatencyReport r;
            lock (gate)
            {
                probe.Expire();
                r = probe.Report();
            }
            Event(FormattableString.Invariant($"latency {r.Sent} {r.Received} {r.Lost} {r.Late} {r.MinUs} {r.MaxUs} ") +
                  Fixed3(r.MeanUs) + FormattableString.Invariant($" {r.P50Us} {r.P95Us} {r.P99Us} ") + Fixed3(r.JitterUs));
            return 0;
        }

        if (mode.Length > 0 && mode[0] == "linktest")
        {
            var lmode = (StructFrame.SfSystem.LinkTestMode)byte.Parse(mode[1], CultureInfo.InvariantCulture);
            uint frames = uint.Parse(mode[2], CultureInfo.InvariantCulture);
            ushort payload = ushort.Parse(mode[3], CultureInfo.InvariantCulture);
            byte tsys = byte.Parse(mode[4], CultureInfo.InvariantCulture);
            byte tcomp = byte.Parse(mode[5], CultureInfo.InvariantCulture);
            LinkTestRunner runner;
            lock (gate)
            {
                runner = new LinkTestRunner(node, NowUs, tsys, tcomp);
            }
            if (!WaitFor(() => TargetUp(tsys, tcomp), 10))
            {
                Event("error target not up");
                return 2;
            }
            lock (gate)
            {
                runner.Start(lmode, testId: 1, seed: 0xC0FFEE, payloadSize: payload, frameCount: frames);
            }
            if (!WaitFor(() => runner.State != LinkTestState.Starting, 2))
            {
                Event("error no ack");
                return 2;
            }
            WaitFor(() => runner.State != LinkTestState.Running || runner.SendingDone, 30);
            if (lmode != StructFrame.SfSystem.LinkTestMode.UPLINK)
            {
                // DOWNLINK/ECHO: give the last frames time to arrive.
                LinkTestCounter? counter = runner.Counter;
                WaitFor(() => counter != null && counter.Received >= frames, 5);
            }
            WaitFor(() => false, 0.3);
            lock (gate)
            {
                runner.Stop();
            }
            WaitFor(() => runner.State == LinkTestState.Done || runner.State == LinkTestState.Failed, 2);
            string line;
            lock (gate)
            {
                string state = runner.State.ToString().ToLowerInvariant();
                LinkTestResult? res = runner.Result;
                StructFrame.SfSystem.LinkTestReport? rep = res?.Report;
                if (res == null || rep == null)
                {
                    line = FormattableString.Invariant($"event linktest_done {state} {(int)runner.Status}");
                }
                else
                {
                    line = FormattableString.Invariant(
                        $"event linktest_done {state} {(int)res.Status} {rep.FramesReceived} {rep.FramesCorrupted} ") +
                        FormattableString.Invariant(
                        $"{rep.FramesLost} {rep.FramesDuplicate} {rep.FramesReordered} {rep.BytesReceived} ") +
                        FormattableString.Invariant($"{rep.FirstToLastUs} {rep.CrcFailures} {rep.SyncRecoveries}");
                }
            }
            Event(line);
            return 0;
        }

        while (!done.IsSet)
        {
            Step();
        }
        return 0;
    }

    // Python's "%.3f" of a non-negative finite double: the exact binary value rounded half to
    // even (string.Format's "F3" rounds an exact tie away from zero).
    private static string Fixed3(double value)
    {
        long bits = BitConverter.DoubleToInt64Bits(value);
        int exp = (int)((bits >> 52) & 0x7FF);
        ulong mant = (ulong)bits & 0xFFFFFFFFFFFFFUL;
        if (exp == 0) exp = 1; else mant |= 1UL << 52;
        int shift = 1075 - exp;                           // value = mant / 2^shift
        ulong scaled = mant * 1000UL;                     // < 2^63
        ulong q;
        if (shift <= 0)
        {
            q = scaled << -shift;                         // integral (values here stay far below 2^64)
        }
        else if (shift >= 64)
        {
            q = 0;                                        // value * 1000 < 1/2
        }
        else
        {
            q = scaled >> shift;
            ulong rem = scaled - (q << shift);
            ulong half = 1UL << (shift - 1);
            if (rem > half || (rem == half && (q & 1) == 1)) q++;
        }
        return FormattableString.Invariant($"{q / 1000}.{q % 1000:D3}");
    }
}
