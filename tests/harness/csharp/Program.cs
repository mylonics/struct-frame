// C# node harness: NodeHarness <sys> <comp> <interval_ms> [k]
// Runs a SystemNode on the Network profile with heartbeats enabled over binary stdin/stdout,
// using the real monotonic clock, and prints its events on stderr (one line each, the node
// driver's "event ..." format, tests/node/README.md). Used by tests/harness/relay.py.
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
        reader.Start();

        Event("ready");
        while (!done.IsSet)
        {
            lock (gate)
            {
                node.Poll(NowMs());
            }
            done.Wait(2);
        }
        return 0;
    }
}
