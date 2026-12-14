// SharpFuzz + libFuzzer harness for the C# AccumulatingReader.
//
// Fuzzing (Linux; see .github/workflows/fuzz.yml and tests/fuzz/README.md):
//   dotnet tool install --global SharpFuzz.CommandLine --version 2.3.0
//   dotnet build tests/fuzz/csharp/Harness -c Release -o out
//   sharpfuzz out/StructFrame.Runtime.dll              # instrument the runtime only
//   libfuzzer-dotnet --target_path=out/Harness corpus -max_total_time=60 -max_len=4096
//
// Replay (any OS, no fuzzing engine): Harness --replay <dir>
//
// Every input is fed to every profile two ways: split in two AddData() calls (the
// cross-buffer path), and byte by byte (stream mode, system messages delivered). Besides
// any exception, a reader that does not drain or a frame whose length exceeds its data is
// a failure. The message table matches tests/fuzz/corpus.py.
using System;
using System.IO;
using SharpFuzz;
using StructFrame;
using StructFrame.Framing;
using StructFrame.Profiles;

internal static class Program
{
    private static readonly ProfileConfig[] Configs =
        { Profiles.Standard, Profiles.Sensor, Profiles.IPC, Profiles.Bulk, Profiles.Network };

    private static MessageInfo? GetInfo(int id) => id switch
    {
        1 => new MessageInfo(8, 11, 22),
        2 => new MessageInfo(32, 33, 44),
        3 => new MessageInfo(100, 55, 66),
        4 => new MessageInfo(1, 77, 88),
        5 => new MessageInfo(200, 99, 111),
        _ => null,
    };

    // A valid frame may be longer than the table says (a newer sender's extension fields)
    // or carry an unknown id, so only the bounds of its data are checked.
    private static void Check(FrameMsgInfo f)
    {
        if (!f.Valid || f.MsgData == null) return;
        if (f.MsgDataOffset < 0 || f.MsgLen < 0 || f.MsgDataOffset + f.MsgLen > f.MsgData.Length)
            throw new InvalidOperationException(
                $"frame [{f.MsgDataOffset}, +{f.MsgLen}) exceeds its data ({f.MsgData.Length} bytes)");
    }

    // Every call either reports nothing or consumes at least one byte.
    private static void Drain(AccumulatingReader reader, int budget)
    {
        for (int i = 0; i <= budget; i++)
        {
            if (!reader.TryNext(out FrameMsgInfo f)) return;
            Check(f);
        }
        throw new InvalidOperationException("reader did not drain");
    }

    private static void Run(byte[] data)
    {
        if (data.Length == 0) return;
        int mid = data.Length / 2;
        foreach (ProfileConfig cfg in Configs)
        {
            var reader = new AccumulatingReader(cfg, 1024, GetInfo);
            reader.AddData(data, 0, mid);
            Drain(reader, data.Length + 1);
            reader.AddData(data, mid, data.Length - mid);
            Drain(reader, data.Length + 1);

            var stream = new AccumulatingReader(cfg, 1024, GetInfo) { DeliverSystemFrames = true };
            foreach (byte b in data) Check(stream.PushByte(b));
        }
    }

    private static int Main(string[] args)
    {
        if (args.Length == 2 && args[0] == "--replay")
        {
            string[] files = Directory.GetFiles(args[1]);
            foreach (string file in files) Run(File.ReadAllBytes(file));
            Console.WriteLine($"replayed {files.Length} inputs");
            return 0;
        }
        Fuzzer.LibFuzzer.Run(span => Run(span.ToArray()));
        return 0;
    }
}
