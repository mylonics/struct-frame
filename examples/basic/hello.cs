// Encode two messages into a Standard-profile byte stream and decode them again.
//
//   struct-frame examples/basic/hello.sf --build-csharp --csharp-path out/csharp
//   dotnet new console -o hello && rm hello/Program.cs && cp examples/basic/hello.cs hello/
//   dotnet add hello reference out/csharp/StructFrame.csproj && dotnet run --project hello
using System;
using StructFrame.Framing;
using StructFrame.Hello;
using StructFrame.Profiles;

// ---- encode ----
var writer = new BufferWriter<StandardProfile>(256);
writer.Write(new Pose { Pitch = 100.0f, YawRate = -1.45f, Sample = 4883 });
writer.Write(new Heartbeat { Id = 23, Type = VehicleType.QUADCOPTER });
byte[] stream = writer.GetData();
Console.WriteLine($"encoded {stream.Length} bytes");

// ---- decode: add chunks as they arrive; TryNext stops once they are used up ----
var reader = new AccumulatingReader<StandardProfile>(getMessageInfo: MessageDefinitions.GetMessageInfo);
reader.AddData(stream);
while (reader.TryNext(out var frame))
{
    switch (MessageDefinitions.Deserialize(frame))
    {
        case Pose pose:
            Console.WriteLine(FormattableString.Invariant(
                $"pose: pitch={pose.Pitch:F1} yaw_rate={pose.YawRate:F2} sample={pose.Sample}"));
            break;
        case Heartbeat hb:
            Console.WriteLine($"heartbeat: id={hb.Id} type={(byte)hb.Type}");
            break;
    }
}
