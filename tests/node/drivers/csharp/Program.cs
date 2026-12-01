// C# node driver: replays a node script from stdin and prints the transcript.
// The script and transcript formats are specified in tests/node/README.md; every language's
// driver must print the same transcript for the same script (tests/test_node_cross_lang.py).
// The message table matches tests/fuzz/corpus.py.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using StructFrame;
using StructFrame.Node;
using StructFrame.Profiles;

internal sealed class AppMessage : IStructFrameMessage
{
    private readonly ushort _msgId;
    private readonly byte[] _payload;
    private readonly byte _magic1;
    private readonly byte _magic2;

    public AppMessage(ushort msgId, byte[] payload, byte magic1, byte magic2)
    {
        _msgId = msgId;
        _payload = payload;
        _magic1 = magic1;
        _magic2 = magic2;
    }

    public ushort GetMsgId() => _msgId;
    public int GetSize() => _payload.Length;
    public byte[] Serialize() => _payload;
    public (byte Magic1, byte Magic2) GetMagicNumbers() => (_magic1, _magic2);
}

internal static class Program
{
    // Application messages: id -> (size, magic1, magic2), as in tests/fuzz/corpus.py.
    private static readonly Dictionary<int, (int Size, byte Magic1, byte Magic2)> Table =
        new Dictionary<int, (int Size, byte Magic1, byte Magic2)>
        {
            { 1, (8, 11, 22) },
            { 2, (32, 33, 44) },
            { 3, (100, 55, 66) },
            { 4, (1, 77, 88) },
            { 5, (200, 99, 111) },
        };

    private static MessageInfo? GetInfo(int id) =>
        Table.TryGetValue(id, out var e) ? new MessageInfo(e.Size, e.Magic1, e.Magic2, e.Size, e.Size) : null;

    private static ProfileConfig ProfileByName(string name) => name switch
    {
        "standard" => Profiles.Standard,
        "sensor" => Profiles.Sensor,
        "ipc" => Profiles.IPC,
        "bulk" => Profiles.Bulk,
        "network" => Profiles.Network,
        _ => throw new ArgumentException("unknown profile " + name),
    };

    // Python int(s, 0) for the forms the scripts use: decimal or 0x hex.
    private static long ParseNum(string s)
    {
        if (s.StartsWith("0x", StringComparison.OrdinalIgnoreCase))
            return long.Parse(s.Substring(2), NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture);
        return long.Parse(s, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture);
    }

    private static Dictionary<string, long> Kv(string[] words, int start)
    {
        var d = new Dictionary<string, long>();
        for (int i = start; i < words.Length; i++)
        {
            int eq = words[i].IndexOf('=');
            d[words[i].Substring(0, eq)] = ParseNum(words[i].Substring(eq + 1));
        }
        return d;
    }

    private static long Get(Dictionary<string, long> d, string key, long dflt) =>
        d.TryGetValue(key, out long v) ? v : dflt;

    private static string Hex(byte[] data, int offset, int count) =>
        Convert.ToHexString(data, offset, count).ToLowerInvariant();

    private static string Hash(uint h) => "0x" + h.ToString("x8", CultureInfo.InvariantCulture);

    private static string Inv(FormattableString s) => FormattableString.Invariant(s);

    private static int Main()
    {
        string text;
        using (var stdin = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false)))
        {
            text = stdin.ReadToEnd();
        }

        var output = new List<string>();
        string profile = "standard";
        var nodeArgs = new Dictionary<string, long>();
        var hbArgs = new Dictionary<string, long>();
        SystemNode? node = null;
        int fail = 0;

        bool Write(byte[] frame)
        {
            if (fail > 0)
            {
                fail--;
                output.Add("blocked " + Hex(frame, 0, frame.Length));
                return false;
            }
            output.Add("tx " + Hex(frame, 0, frame.Length));
            return true;
        }

        SystemNode Build()
        {
            var hb = new HeartbeatConfig
            {
                Enabled = hbArgs.Count > 0 && Get(hbArgs, "enabled", 1) != 0,
                IntervalMs = (ushort)Get(hbArgs, "interval", 1000),
                NodeType = (byte)Get(hbArgs, "node_type", 0),
                StatsEvery = (uint)Get(hbArgs, "stats_every", 0),
                TimeoutFactor = (uint)Get(hbArgs, "k", 3),
            };
            var n = new SystemNode(ProfileByName(profile), GetInfo, Write,
                                   sysId: (byte)Get(nodeArgs, "sys", 0), compId: (byte)Get(nodeArgs, "comp", 0),
                                   wireHash: (uint)Get(nodeArgs, "wire_hash", 0),
                                   maxPeers: (int)Get(hbArgs, "max_peers", 16), heartbeat: hb);
            NodeEvents e = n.Events;
            e.OnPeerUp = p => output.Add(Inv($"event peer_up {p.SysId} {p.CompId}"));
            e.OnPeerDown = p => output.Add(Inv($"event peer_down {p.SysId} {p.CompId}"));
            e.OnRestart = p => output.Add(Inv($"event restart {p.SysId} {p.CompId} {p.Counter} {p.UptimeMs}"));
            e.OnStateChange = (p, old) => output.Add(Inv($"event state_change {p.SysId} {p.CompId} {old} {p.State}"));
            e.OnSchemaMismatch = (p, h) => output.Add(Inv($"event schema_mismatch {p.SysId} {p.CompId} ") + Hash(h));
            e.OnLinkStats = (p, s) => output.Add(Inv(
                $"event link_stats {p.SysId} {p.CompId} {s.RxBytes} {s.TxBytes} {s.RxFrames} {s.TxFrames} ") + Inv(
                $"{s.CrcFailures} {s.SyncRecoveries} {s.SeqGaps} {s.LenErrors}"));
            return n;
        }

        foreach (string raw in text.Split(new[] { '\n', '\r' }))
        {
            int hash = raw.IndexOf('#');
            string line = hash >= 0 ? raw.Substring(0, hash) : raw;
            string[] words = line.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
            if (words.Length == 0) continue;
            string cmd = words[0];
            if (cmd == "profile")
            {
                profile = words[1];
            }
            else if (cmd == "node")
            {
                nodeArgs = Kv(words, 1);
            }
            else if (cmd == "heartbeat")
            {
                hbArgs = Kv(words, 1);
            }
            else
            {
                node ??= Build();
                if (cmd == "state")
                {
                    node.State = (StructFrame.SfSystem.NodeState)(byte)ParseNum(words[1]);
                }
                else if (cmd == "feed")
                {
                    byte[] data = Convert.FromHexString(string.Join("", words, 2, words.Length - 2));
                    foreach (FrameMsgInfo f in node.Feed(data, (uint)ParseNum(words[1])))
                        output.Add(Inv($"app {f.MsgId} ") + Hex(f.MsgData!, f.MsgDataOffset, f.MsgLen));
                }
                else if (cmd == "poll")
                {
                    node.Poll((uint)ParseNum(words[1]));
                }
                else if (cmd == "writefail")
                {
                    fail = (int)ParseNum(words[1]);
                }
                else if (cmd == "send")
                {
                    int id = (int)ParseNum(words[1]);
                    var entry = Table[id];
                    node.Send(new AppMessage((ushort)id, Convert.FromHexString(words[2]), entry.Magic1, entry.Magic2));
                }
                else if (cmd == "peers")
                {
                    foreach (Peer p in node.Peers)
                        output.Add(Inv($"peer {p.SysId} {p.CompId} {(p.Up ? 1 : 0)} {p.Counter} {p.UptimeMs} ") +
                                   Inv($"{p.IntervalMs} {p.State} ") + Hash(p.WireHash) +
                                   Inv($" {p.NodeType} {p.Flags} {p.Lost} {p.LastMs}"));
                }
                else
                {
                    Console.Error.WriteLine("unknown command '" + cmd + "'");
                    return 1;
                }
            }
        }
        node ??= Build();
        NodeDiagnostics d = node.Diagnostics;
        output.Add(Inv($"diag {d.CntCrcFailures} {d.CntLenErrors} {d.CntSeqGaps} {d.CntSystemFrames} ") +
                   Inv($"{d.CntSystemRejected} {d.RxFrames} {d.RxBytes} {d.TxFrames} {d.TxBytes} {d.PeersDropped}"));

        var sb = new StringBuilder();
        foreach (string l in output) sb.Append(l).Append('\n');
        byte[] bytes = new UTF8Encoding(false).GetBytes(sb.ToString());
        using (Stream stdout = Console.OpenStandardOutput())
        {
            stdout.Write(bytes, 0, bytes.Length);
            stdout.Flush();
        }
        return 0;
    }
}
