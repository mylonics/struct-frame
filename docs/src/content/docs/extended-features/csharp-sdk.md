---
title: C# SDK
description: C# SDK with async/await-based transport layers for .NET applications.
---

The C# SDK provides async/await-based transport layers for .NET applications using C# 11+ static abstract interface members.

## Requirements

- .NET 10 SDK or newer (the generated project targets `net10.0`)
- For serial port support: `System.IO.Ports` NuGet package
- For network transports: `NetCoreServer` NuGet package

## Installation

Generate C# code (messages, framing, SDK core, and `.csproj`):

```bash
struct-frame messages.sf --build-csharp --csharp-path Generated/
```

The Serial, TCP, UDP and WebSocket transport implementations are always copied to `Framework/Sdk/Transports/`; they are compiled only when you enable them in the build (see [Transport Compilation](#transport-compilation)).

### Generation Options

```bash
# With custom namespace (default: StructFrame)
struct-frame messages.sf --build-csharp --csharp-namespace MyApp.Protocol

# With equality operators
struct-frame messages.sf --build-csharp --equality
```

### Generated Output Structure

```
Generated/
├── StructFrame.csproj              # Always generated
├── Framework/                      # Framing & SDK boilerplate
│   ├── Framing/                    # Frame encoders, parsers, readers, writers
│   ├── Profiles/                   # Frame profiles (Standard, Sensor, IPC, etc.)
│   ├── Sdk/                        # SDK core (StructFrameSdk, Transport base)
│   │   └── Transports/             # Always copied; compiled via the .csproj properties below
│   │       ├── SerialTransport.cs
│   │       ├── TcpTransport.cs
│   │       ├── UdpTransport.cs
│   │       └── WebSocketTransport.cs
│   └── Types/                      # Base types (FrameMsgInfo, IStructFrameMessage, etc.)
└── <PackageName>/                  # One folder per proto package (PascalCase)
    ├── Enums/                      # One file per enum
    ├── Messages/                   # One file per message
    ├── MessageDefinitions.cs       # Message registry
    └── SdkInterface.cs             # Always generated
```

### Transport Compilation

Transport implementations are always copied but excluded from compilation by default in the `.csproj`. Enable them at build time:

```bash
# Serial transport (System.IO.Ports)
dotnet build -p:IncludeSerialTransport=true

# Network transports: TCP, UDP, WebSocket (NetCoreServer)
dotnet build -p:IncludeNetCoreServer=true

# Both
dotnet build -p:IncludeSerialTransport=true -p:IncludeNetCoreServer=true
```

## Basic Usage

The SDK client uses the unified `FrameProfiles` infrastructure for encoding and parsing:

```csharp no-compile
using StructFrame;
using StructFrame.Sdk;

// Configure the SDK with required parameters
var config = new StructFrameSdkConfig(
    transport: new TcpTransport(new TcpTransportConfig { Host = "192.168.1.100", Port = 8080 }),
    getMessageInfo: MessageDefinitions.GetMessageInfo,
    profile: Profiles.Standard,  // optional, default is Standard
    debug: true                  // optional, default is false
);

var sdk = new StructFrameSdk(config);
await sdk.ConnectAsync();

// Subscribe to messages - type-safe with compile-time dispatch
sdk.Subscribe<SensorDataMessage>(msg => {
    Console.WriteLine($"Sensor value: {msg.Value}, ID: {msg.GetMsgId()}");
});

// Subscribe to every complete frame (valid and CRC-failed complete frames)
sdk.FrameReceived += frame => {
    Console.WriteLine($"Frame ID: {frame.MsgId}, Valid: {frame.Valid}, Size: {frame.FrameSize}");
};

// Send messages (uses IStructFrameMessage interface)
var command = new CommandMessage { Action = 1 };
await sdk.SendAsync(command);

// Handle unregistered message types
sdk.UnhandledMessage += frame => {
    Console.WriteLine($"Unknown message ID: {frame.MsgId}");
};
```

## Frame Forwarding And Send Modes

The C# SDK has three send paths:

- `SendAsync(message)` for normal typed message sending (SDK serializes + frames)
- `Send(frameInfo)` to re-encode from parsed payload metadata for the current profile
- `SendDirect(frameInfo)` to forward original frame bytes without re-encoding

Use `SendDirect(frameInfo)` only when source and destination use the same profile.
Use `Send(frameInfo)` when forwarding between different profiles.

```csharp no-compile
using StructFrame;
using StructFrame.Sdk;

var sdk = new StructFrameSdk(new StructFrameSdkConfig(
    transport: transport,
    getMessageInfo: MessageDefinitions.GetMessageInfo,
    profile: Profiles.Standard
));

await sdk.ConnectAsync();

sdk.FrameReceived += async frame =>
{
    // Fast path: no re-encode, forwards original wire bytes
    if (!frame.FrameData.IsEmpty)
    {
        await sdk.SendDirect(frame);
    }
};

// Typed send
await sdk.SendAsync(new CommandMessage { Action = 1 });

// Re-encode send from parsed frame metadata
FrameMsgInfo parsed = default; // from BufferParser/AccumulatingReader
await sdk.Send(parsed);
```

## Generated SDK Interface

When you generate with `--sdk`, a type-safe `SdkInterface` class is generated for each package. This provides convenience methods for sending and subscribing to specific message types:

```csharp no-compile
using StructFrame;
using StructFrame.Sdk;
using StructFrame.MyPackage.Sdk;

// Create the base SDK
var config = new StructFrameSdkConfig(
    transport: new TcpTransport(new TcpTransportConfig { Host = "192.168.1.100", Port = 8080 }),
    getMessageInfo: MessageDefinitions.GetMessageInfo
);
var sdk = new StructFrameSdk(config);

// Create the package-specific interface (the generated class is named Client, in the
// StructFrame.<Package>.Sdk namespace)
var myPackageSdk = new Client(sdk);

// Type-safe subscribe methods for each message
myPackageSdk.SubscribeSensorData(msg => {
    Console.WriteLine($"Sensor: {msg.Value}");
});

myPackageSdk.SubscribeStatusUpdate(msg => {
    Console.WriteLine($"Status: {msg.Code}");
});

// Type-safe send methods for each message
await myPackageSdk.SendCommand(new Command { Action = 1 });

// Or send with individual field values
await myPackageSdk.SendCommand(action: 1);

// Access underlying SDK for advanced usage
await myPackageSdk.Sdk.ConnectAsync();
```

## Message Interface

Generated messages implement `IStructFrameMessage<T>` which provides:

```csharp no-compile
public interface IStructFrameMessage<TSelf> : IStructFrameMessage 
    where TSelf : IStructFrameMessage<TSelf>
{
    /// <summary>
    /// Deserialize a message from frame info (static abstract)
    /// </summary>
    static abstract TSelf Deserialize(FrameMsgInfo frame);
}

public interface IStructFrameMessage
{
    ushort GetMsgId();
    int GetSize();
    byte[] Serialize();
    (byte Magic1, byte Magic2) GetMagicNumbers();
}
```

This enables compile-time dispatch for deserialization without reflection:

```csharp no-compile
// The SDK internally calls T.Deserialize(frame) directly
sdk.Subscribe<SensorDataMessage>(msg => {
    // msg is already deserialized - no reflection needed
});
```

## Message Registry

The generated code includes a `MessageDefinitions` class that provides:

### Message Lookup by ID

```csharp no-compile
using StructFrame.MyPackage;

// Get message info by ID (required for SDK configuration)
var info = MessageDefinitions.GetMessageInfo(SensorDataMessage.MsgId);
Console.WriteLine($"Size: {info?.Size}, Magic: {info?.Magic1:X2}{info?.Magic2:X2}");
```

### Enumerate All Messages

```csharp no-compile
// Get all registered message types
foreach (var entry in MessageDefinitions.GetAllMessages())
{
    Console.WriteLine($"Message: {entry.Name} (ID: {entry.Id}, Size: {entry.MaxSize})");
}
```

## Transports

### TCP

```csharp no-compile
using StructFrame.Sdk;

var transport = new TcpTransport(new TcpTransportConfig { Host = "192.168.1.100", Port = 8080 });
await transport.ConnectAsync();
await transport.SendAsync(data);
```

### UDP

```csharp no-compile
using StructFrame.Sdk;

var transport = new UdpTransport(new UdpTransportConfig { RemoteHost = "192.168.1.100", RemotePort = 8080 });
await transport.ConnectAsync();
await transport.SendAsync(data);
```

### WebSocket

Needs the NetCoreServer package: build the generated project with `-p:IncludeNetCoreServer=true`. Only `ws://` endpoints are supported. `ConnectAsync` completes once the WebSocket handshake has finished, and throws if the connection or handshake fails within `TimeoutMs`.

```csharp no-compile
using StructFrame.Sdk;

var transport = new WebSocketTransport(new WebSocketTransportConfig { Url = "ws://192.168.1.100:8080/telemetry" });
await transport.ConnectAsync();
await transport.SendAsync(data);
```

### Serial

The serial transport uses `System.IO.Ports.SerialPort.BaseStream` for reliable async reading, which is more robust than the event-based `DataReceived` approach.

```csharp no-compile
using StructFrame.Sdk;

var config = new SerialTransportConfig
{
    PortName = "COM3",
    BaudRate = 115200,
    DataBits = 8,
    Parity = System.IO.Ports.Parity.None,
    StopBits = System.IO.Ports.StopBits.One
};

var transport = new SerialTransport(config);
await transport.ConnectAsync();
await transport.SendAsync(data);
```

## Async/Await Patterns

```csharp no-compile
public async Task RunAsync()
{
    var config = new StructFrameSdkConfig(
        transport: new TcpTransport(new TcpTransportConfig { Host = "localhost", Port = 8080 }),
        getMessageInfo: MessageDefinitions.GetMessageInfo
    );
    
    var sdk = new StructFrameSdk(config);
    
    sdk.Subscribe<StatusMessage>(HandleStatus);
    
    await sdk.ConnectAsync();
    
    // SDK handles incoming data automatically via transport events
    // Send messages as needed
    await sdk.SendAsync(new CommandMessage { Action = 1 });
}

void HandleStatus(StatusMessage msg)
{
    Console.WriteLine($"Received status: {msg.Code}");
}
```

## Envelope Message Support

When you have envelope messages (messages with `is_envelope = true`), the SDK generates convenient helper methods:

```csharp no-compile
using StructFrame.MyPackage.Sdk;

// Create the SDK interface
var sdk = new Client(baseSdk);

// Send a payload wrapped in an envelope - multiple overloads available:

// Overload 1: Pass the message object plus envelope fields
var adcCmd = new ADCCommand { Channel = 1, SampleRate = 1000, Enable = true };
await sdk.SendADCCommandViaCommandEnvelope(adcCmd, sequenceNumber: 42, priority: 1, runImmediately: true);

// Overload 2: Pass all fields flat (payload fields + envelope fields)
await sdk.SendADCCommandViaCommandEnvelope(
    channel: 1,
    sampleRate: 1000,
    enable: true,
    sequenceNumber: 42,
    priority: 1,
    runImmediately: true
);
```

The naming convention is `Send{PayloadType}Via{EnvelopeName}`. This pattern:

- Automatically wraps the payload in the envelope message
- Sets the discriminator field correctly (msgid or field_order)
- Handles serialization and framing
- Works with both `msgid` and `field_order` discriminator types

## Heartbeat

Set `Node` on the configuration and the SDK owns a [`SystemNode`](/struct-frame/extended-features/heartbeat/):
received bytes go through it, so heartbeats and other system messages are handled before your
subscriptions see anything; a `System.Threading.Timer` runs its timers while connected; and
`SendAsync(message)` numbers your messages from the node's sequence counter, shared with its
heartbeats. Without `Node` the SDK behaves as before.

```csharp no-compile
using StructFrame;
using StructFrame.Node;
using StructFrame.Sdk;

var sdk = new StructFrameSdk(new StructFrameSdkConfig(transport, MessageDefinitions.GetMessageInfo, Profiles.Network)
{
    Node = new SdkNodeConfig
    {
        SysId = 1,
        CompId = 1,
        WireHash = AllPackages.WIRE_HASH,               // every package together
        Heartbeat = new HeartbeatConfig { Enabled = true, IntervalMs = 500 },
    },
});
sdk.Node!.Events.OnPeerDown = peer => Console.WriteLine($"lost {peer.SysId}");
await sdk.ConnectAsync();                                // starts the poll timer
await sdk.SendAsync(new Status { Battery = 87 });        // takes the node's next sequence number
Console.WriteLine(sdk.Diagnostics.CntValidFrames);
await sdk.DisconnectAsync();                             // stops it
```

Passing `seq`, `sysId` or `compId` to `SendAsync` writes them as given and bypasses the node's
counter. Node events run on the receive thread or the timer with the node's lock held, so keep
them short and do not wait on a send inside them. `NodeDiagnostics` adds the node's rx/tx and
peer counters to the reader's.

Every node answers Pings (`Node.RespondToPing`, on by default). With a node, `LatencyAsync`
measures round-trip times: it sends `count` Pings `intervalMs` apart through a `LatencyProbe`,
waits up to `timeoutMs` for the last Pongs and returns a `LatencyReport` (sent, received, lost,
late, min/max/mean, p50/p95/p99 and jitter, in microseconds). For link tests, create a
`LinkTestResponder(sdk.Node)` on the serving side and drive a `LinkTestRunner` on the other; both
are sans-IO classes in `StructFrame.Node` that run inside the SDK's node (lock the node through
the SDK's calls, as above).

```csharp no-compile
LatencyReport r = await sdk.LatencyAsync(count: 20, intervalMs: 10, padding: 16, targetSys: 2, targetComp: 1);
Console.WriteLine($"p50 {r.P50Us} us, p99 {r.P99Us} us, lost {r.Lost}");
```

## .NET Platform Support

The generated `StructFrame.csproj` targets `net10.0`, and .NET 11 and later apps consume that build as is. To build for other frameworks, pass `-p:TargetFrameworks=net11.0` (plural: NuGet restore ignores a global `TargetFramework`, so `-p:TargetFramework` fails with NETSDK1005), or set `TargetFramework` or `TargetFrameworks` (for example `net10.0;net11.0`) in a `Directory.Build.props` in the consuming repository. Only `net10.0` is built and tested.

The project also generates `StructFrame.xml` for IntelliSense (turn it off with `GenerateDocumentationFile=false`), and gets Source Link from the .NET SDK. Do not add a `Microsoft.SourceLink.*` 8.x package: it replaces the SDK's copy and pulls in `Microsoft.Build.Tasks.Git` 8.0.0, which is flagged by GHSA-23fw-v26w-5fgq.

