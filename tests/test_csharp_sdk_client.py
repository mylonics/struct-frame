#!/usr/bin/env python3
"""The generated C# ``Client`` (``SdkInterface.cs``) and ``StructFrameSdk.LatencyAsync``.

``Client.Send{Msg}(message)`` with no header fields used to pass ``seq = 0, sysId = 0,
compId = 0`` explicitly, so it bypassed the SDK's node: every frame went out with sequence 0
and no identity while heartbeats counted on separately. It now sends through the node, like
``StructFrameSdk.SendAsync(message)``; explicit header fields still bypass it.

``LatencyAsync`` (Phase F1) runs a ping probe from one node-enabled SDK against another over
an in-process link; every Ping must be answered and the report must be consistent.

Skipped without ``dotnet`` unless ``SF_REQUIRE_LANGS`` lists ``csharp`` (as in CI).
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_utils import run_generator

SCHEMA = """package tele;

message Sample @1 {
  uint32 value;
}
"""

CS_PROGRAM = r"""#nullable enable
using System;
using System.Collections.Generic;
using System.Threading.Tasks;
using StructFrame;
using StructFrame.Node;
using StructFrame.Profiles;
using StructFrame.Sdk;
using StructFrame.Tele;
using StructFrame.Tele.Sdk;

/// Records every frame; with a peer, also delivers it to the peer straight away.
internal sealed class Wire : ITransport
{
    private readonly List<byte[]> _sent = new List<byte[]>();
    public Wire? Peer { get; set; }
    public bool IsConnected { get; private set; }
    public Task ConnectAsync() { IsConnected = true; return Task.CompletedTask; }
    public Task DisconnectAsync() { IsConnected = false; return Task.CompletedTask; }
    public Task<int> SendAsync(byte[] data) => SendAsync(new ReadOnlyMemory<byte>(data));
    public Task<int> SendAsync(ReadOnlyMemory<byte> data)
    {
        byte[] copy = data.ToArray();
        lock (_sent) _sent.Add(copy);
        Peer?.DataReceived(Peer, copy);
        return Task.FromResult(copy.Length);
    }
    public event EventHandler<byte[]> DataReceived = delegate { };
    public event EventHandler<Exception> ErrorOccurred { add { } remove { } }
    public event EventHandler ConnectionClosed { add { } remove { } }
    public List<byte[]> Drain()
    {
        lock (_sent)
        {
            var all = new List<byte[]>(_sent);
            _sent.Clear();
            return all;
        }
    }
}

internal static class Program
{
    private static void Check(bool ok, string what)
    {
        if (!ok) throw new Exception("check failed: " + what);
    }

    private static StructFrameSdk Sdk(Wire wire, byte sysId, byte compId) =>
        new StructFrameSdk(new StructFrameSdkConfig(wire, id => MessageDefinitions.GetMessageInfo(id),
                                                    Profiles.Network, 2048)
        {
            // Heartbeats off: the only frames are the ones the test sends.
            Node = new SdkNodeConfig { SysId = sysId, CompId = compId,
                                       Heartbeat = new HeartbeatConfig { Enabled = false } },
        });

    // Network frame: 90 78 SEQ SYS COMP LEN LEN PKG ID payload CRC CRC
    private static string Header(byte[] f) => $"{f[2]} {f[3]} {f[4]}";

    private static async Task Run()
    {
        // --- Client.Send{Msg} goes through the node unless header fields are given.
        var wa = new Wire();
        StructFrameSdk a = Sdk(wa, 5, 6);
        var client = new Client(a);
        Check((await client.SendSample(new Sample { Value = 1 })).Success, "send 1");
        Check((await client.SendSample(2u)).Success, "send 2 (field overload)");
        Check((await client.SendSample(new Sample { Value = 3 }, seq: 9)).Success, "send 3 (explicit seq)");
        Check((await client.SendSample(new Sample { Value = 4 }, sysId: 7, compId: 8)).Success, "send 4 (explicit ids)");
        Check((await client.SendSample(new Sample { Value = 5 })).Success, "send 5");
        var headers = new List<string>();
        foreach (byte[] f in wa.Drain()) headers.Add(Header(f));
        // Node frames take the node's sequence (0, 1, 2) and identity; explicit fields are
        // written as given (unset ones 0) and leave the node's counter alone.
        string got = string.Join(",", headers);
        Check(got == "0 5 6,1 5 6,9 0 0,0 7 8,2 5 6", got);

        // Without a node, an unset header is all zeros, as before.
        var wn = new Wire();
        var plain = new StructFrameSdk(new StructFrameSdkConfig(wn, id => MessageDefinitions.GetMessageInfo(id),
                                                                Profiles.Network, 2048));
        var plainClient = new Client(plain);
        await plainClient.SendSample(new Sample { Value = 1 });
        await plainClient.SendSample(new Sample { Value = 1 }, seq: 4);
        headers.Clear();
        foreach (byte[] f in wn.Drain()) headers.Add(Header(f));
        got = string.Join(",", headers);
        Check(got == "0 0 0,4 0 0", got);

        // --- LatencyAsync against a peer node that answers Pings (on by default).
        Wire w1 = new Wire(), w2 = new Wire();
        w1.Peer = w2;
        w2.Peer = w1;
        StructFrameSdk initiator = Sdk(w1, 1, 1), responder = Sdk(w2, 2, 1);
        LatencyReport rep = await initiator.LatencyAsync(count: 5, intervalMs: 5, targetSys: 2, targetComp: 1,
                                                         timeoutMs: 2000);
        Check(rep.Sent == 5 && rep.Received == 5 && rep.Lost == 0 && rep.Late == 0,
              $"latency counts sent={rep.Sent} received={rep.Received} lost={rep.Lost} late={rep.Late}");
        Check(rep.MinUs <= rep.P50Us && rep.P50Us <= rep.P95Us && rep.P95Us <= rep.P99Us && rep.P99Us <= rep.MaxUs,
              $"latency order {rep.MinUs} {rep.P50Us} {rep.P95Us} {rep.P99Us} {rep.MaxUs}");
        Check(rep.MeanUs >= rep.MinUs && rep.MeanUs <= rep.MaxUs && rep.JitterUs >= 0, "latency mean/jitter");

        // A probe aimed at a node that is not there loses every Ping.
        LatencyReport none = await initiator.LatencyAsync(count: 2, intervalMs: 1, targetSys: 42, targetComp: 1,
                                                          timeoutMs: 50);
        Check(none.Sent == 2 && none.Received == 0 && none.Lost == 2, $"no target: {none.Received} {none.Lost}");

        // Without a node there is nothing to probe with.
        bool threw = false;
        try { await plain.LatencyAsync(count: 1); }
        catch (InvalidOperationException) { threw = true; }
        Check(threw, "LatencyAsync without a node throws");

        a.Dispose();
        plain.Dispose();
        initiator.Dispose();
        responder.Dispose();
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


def _dotnet() -> str:
    dotnet = shutil.which("dotnet")
    if dotnet is None:
        required = {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",")}
        if "csharp" in required:
            pytest.fail("csharp required (SF_REQUIRE_LANGS) but dotnet is not installed")
        pytest.skip("dotnet not installed")
    return dotnet


def test_csharp_client_and_latency(tmp_path: Path):
    dotnet = _dotnet()
    schema = tmp_path / "tele.sf"
    schema.write_text(SCHEMA, encoding="utf-8")
    gen = tmp_path / "gen"
    r = run_generator(schema, "--build_csharp", "--csharp_path", str(gen), "--sdk")
    assert r.returncode == 0, r.stdout + r.stderr

    app = tmp_path / "app"
    app.mkdir()
    (app / "app.csproj").write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>net10.0</TargetFramework>
    <Nullable>enable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
  </PropertyGroup>
  <ItemGroup>
    <ProjectReference Include="{(gen / 'StructFrame.csproj').as_posix()}" />
  </ItemGroup>
</Project>
""", encoding="utf-8")
    (app / "Program.cs").write_text(CS_PROGRAM, encoding="utf-8")
    run = subprocess.run([dotnet, "run", "--project", str(app / "app.csproj")],
                         capture_output=True, text=True, timeout=1500)
    subprocess.run([dotnet, "build-server", "shutdown"], capture_output=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.strip().endswith("OK"), run.stdout
