#!/usr/bin/env python3
"""The C# ``StructFrameSdk`` with and without its optional ``SystemNode`` (plan 6.8).

Two node-enabled SDKs talk over an in-memory transport: heartbeats flow, ``OnPeerUp`` /
``OnPeerDown`` fire, application messages still reach their subscribers, and
``SendAsync(message)`` shares the node's transmit sequence with its heartbeats while explicit
header fields bypass it. The poll timer sends heartbeats while connected and stops on
disconnect. Without a node the SDK behaves as before (system messages hidden from
subscribers, header fields as given).
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

BOILERPLATE = Path(__file__).resolve().parents[1] / "src" / "struct_frame" / "boilerplate"

CS_PROGRAM = r"""#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using StructFrame;
using StructFrame.Node;
using StructFrame.Profiles;
using StructFrame.Sdk;

internal sealed class App : IStructFrameMessage<App>
{
    public byte[] Data { get; set; } = new byte[8];
    public ushort GetMsgId() => 1;
    public int GetSize() => 8;
    public byte[] Serialize() => (byte[])Data.Clone();
    public (byte Magic1, byte Magic2) GetMagicNumbers() => (11, 22);
    public static App Deserialize(FrameMsgInfo frame) => new App { Data = frame.GetPayloadSpan().ToArray() };
}

/// One end of an in-memory link: sent frames queue up until the test delivers them.
internal sealed class Wire : ITransport
{
    private readonly List<byte[]> _sent = new List<byte[]>();
    public bool IsConnected { get; private set; }
    public Task ConnectAsync() { IsConnected = true; return Task.CompletedTask; }
    public Task DisconnectAsync() { IsConnected = false; return Task.CompletedTask; }
    public Task<int> SendAsync(byte[] data) => SendAsync(new ReadOnlyMemory<byte>(data));
    public Task<int> SendAsync(ReadOnlyMemory<byte> data)
    {
        lock (_sent) _sent.Add(data.ToArray());
        return Task.FromResult(data.Length);
    }
    public event EventHandler<byte[]> DataReceived = delegate { };
    public event EventHandler<Exception> ErrorOccurred { add { } remove { } }
    public event EventHandler ConnectionClosed { add { } remove { } }
    public int Count { get { lock (_sent) return _sent.Count; } }
    public List<byte[]> Drain()
    {
        lock (_sent)
        {
            var all = new List<byte[]>(_sent);
            _sent.Clear();
            return all;
        }
    }
    public void Deliver(List<byte[]> frames) => DataReceived(this, frames.SelectMany(f => f).ToArray());
}

internal static class Program
{
    private static void Check(bool ok, string what)
    {
        if (!ok) throw new Exception("check failed: " + what);
    }

    private static StructFrameSdk Sdk(Wire wire, byte sysId, ushort interval = 100, int pollMs = 10)
    {
        var config = new StructFrameSdkConfig(wire, id => id == 1 ? new MessageInfo(8, 11, 22) : null, Profiles.Network, 2048)
        {
            Node = new SdkNodeConfig
            {
                SysId = sysId,
                CompId = 1,
                Heartbeat = new HeartbeatConfig { Enabled = true, IntervalMs = interval },
                PollIntervalMs = pollMs,
            },
        };
        return new StructFrameSdk(config);
    }

    private static async Task Run()
    {
        var events = new List<string>();
        Wire wa = new Wire(), wb = new Wire();
        StructFrameSdk a = Sdk(wa, 1), b = Sdk(wb, 2);
        SystemNode nodeA = a.Node!, nodeB = b.Node!;
        nodeA.Events.OnPeerUp = p => events.Add($"a peer_up {p.SysId} {p.CompId}");
        nodeB.Events.OnPeerUp = p => events.Add($"b peer_up {p.SysId} {p.CompId}");
        nodeB.Events.OnPeerDown = p => events.Add($"b peer_down {p.SysId} {p.CompId}");

        // Heartbeats flow both ways and each side sees the other come up.
        a.Poll(0);
        b.Poll(0);
        wb.Deliver(wa.Drain());
        wa.Deliver(wb.Drain());
        Check(string.Join(",", events) == "b peer_up 1 1,a peer_up 2 1", string.Join(",", events));
        Check(nodeB.Peers[0].Counter == 0, "counter 0");

        // Application messages still dispatch, and share the node's sequence (heartbeat 0,
        // app 1, heartbeat 2) and its identity.
        var seen = new List<byte[]>();
        var headers = new List<string>();
        b.Subscribe<App>(m => seen.Add(m.Data));
        b.FrameReceived += f => headers.Add($"{f.Seq} {f.SysId} {f.CompId}");
        SendResult r = await a.SendAsync(new App { Data = new byte[] { 1, 2, 3, 4, 5, 6, 7, 8 } });
        Check(r.Success && r.AttemptedBytes == 8 + Profiles.Network.Overhead && r.BytesWritten == r.AttemptedBytes,
              "send result");
        a.Poll(100);
        wb.Deliver(wa.Drain());
        Check(seen.Count == 1 && seen[0].SequenceEqual(new byte[] { 1, 2, 3, 4, 5, 6, 7, 8 }), "app dispatched");
        Check(string.Join(",", headers) == "1 1 1", string.Join(",", headers));
        Check(nodeB.Peers[0].Counter == 1, "counter 1");
        ParserDiagnostics d = b.Diagnostics;
        Check(d.CntValidFrames == 3 && d.CntSystemFrames == 2 && d.CntSeqGaps == 0,
              $"diag {d.CntValidFrames} {d.CntSystemFrames} {d.CntSeqGaps}");
        NodeDiagnostics nd = b.NodeDiagnostics!;
        Check(nd.RxFrames == 3 && nd.CntValidFrames == 3, "node diag");

        // Explicit header fields bypass the node: written as given, the node's counter untouched.
        await a.SendAsync(new App(), 7, 3, 4);
        a.Poll(200);
        List<byte[]> sent = wa.Drain();
        Check(sent.Count == 2, "two frames");
        Check(sent[0][2] == 7 && sent[0][3] == 3 && sent[0][4] == 4, "explicit header");
        Check(sent[1][2] == 3 && sent[1][3] == 1 && sent[1][4] == 1, "heartbeat seq 3");

        // b stops hearing a: down after 3 x 100 ms (strictly later), on b's feed clock.
        uint last = nodeB.Peers[0].LastMs;
        b.Poll(last + 300);
        Check(events.Count == 2, "still up at the boundary");
        b.Poll(last + 301);
        Check(events.Last() == "b peer_down 1 1", events.Last());

        // Without a node: unchanged behaviour.
        var wc = new Wire();
        var c = new StructFrameSdk(new StructFrameSdkConfig(wc, id => id == 1 ? new MessageInfo(8, 11, 22) : null,
                                                            Profiles.Network, 2048));
        Check(c.Node == null && c.NodeDiagnostics == null, "no node");
        var seenC = new List<string>();
        c.FrameReceived += f => seenC.Add($"{f.MsgId} {f.Seq} {f.SysId}");
        await c.SendAsync(new App());
        await c.SendAsync(new App(), 5, 3, 4);
        List<byte[]> cs = wc.Drain();
        Check(cs[0][2] == 0 && cs[0][3] == 0 && cs[1][2] == 5 && cs[1][3] == 3, "header fields without a node");
        c.Poll(0);   // no-op
        Check(wc.Count == 0, "poll without a node sends nothing");
        a.Poll(300);
        var mixed = wa.Drain();
        mixed.Add(cs[1]);
        wc.Deliver(mixed);
        Check(string.Join(",", seenC) == "1 5 3", string.Join(",", seenC));
        Check(c.Diagnostics.CntValidFrames == 2 && c.Diagnostics.CntSystemFrames == 1, "diag without a node");

        // The poll timer sends heartbeats while connected and stops on disconnect.
        var wd = new Wire();
        StructFrameSdk sdkD = Sdk(wd, 9, interval: 20, pollMs: 5);
        await sdkD.ConnectAsync();
        await Task.Delay(300);
        await sdkD.DisconnectAsync();
        int n = wd.Count;
        Check(n >= 3, $"timer heartbeats: {n}");
        await Task.Delay(100);
        Check(wd.Count == n, "timer stopped");
        sdkD.Dispose();
        a.Dispose();
        b.Dispose();
        c.Dispose();
    }

    private static async Task<int> Main()
    {
        try
        {
            await Run();
        }
        catch (Exception ex)
        {
            Console.WriteLine(ex.ToString());
            return 1;
        }
        Console.WriteLine("OK");
        return 0;
    }
}
"""


def test_csharp_sdk_node(tmp_path):
    dotnet = shutil.which("dotnet")
    if dotnet is None:
        pytest.skip("dotnet not installed")
    fw = (BOILERPLATE / "csharp" / "Framework").as_posix()
    proj = tmp_path / "sdknode"
    proj.mkdir()
    (proj / "sdknode.csproj").write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>net10.0</TargetFramework>
    <Nullable>enable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
    <AllowUnsafeBlocks>true</AllowUnsafeBlocks>
  </PropertyGroup>
  <ItemGroup>
    <Compile Include="{fw}/Types/**/*.cs;{fw}/Framing/**/*.cs;{fw}/Profiles/**/*.cs;{fw}/SfSystem/**/*.cs;{fw}/Node/**/*.cs;{fw}/Sdk/*.cs" />
  </ItemGroup>
</Project>
""", encoding="utf-8")
    (proj / "Program.cs").write_text(CS_PROGRAM, encoding="utf-8")
    run = subprocess.run([dotnet, "run", "--project", str(proj / "sdknode.csproj")],
                         capture_output=True, text=True, timeout=1500)
    subprocess.run([dotnet, "build-server", "shutdown"], capture_output=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.strip().endswith("OK"), run.stdout
