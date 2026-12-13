#nullable enable

using System;
using System.Collections.Generic;
using StructFrame;
using StructFrame.Profiles;
using StructFrame.SfSystem;

namespace StructFrame.Framing
{
    /// <summary>
    /// System messages: struct-frame's own messages (heartbeat, ping, link tests, RPC).
    /// </summary>
    /// <remarks>
    /// A system message is an ordinary frame of the active profile whose message id is 0 (and
    /// whose package id is 0 on profiles that have one). The first payload byte is the system
    /// message id (<see cref="StructFrame.SfSystem"/>), followed by the message's fixed fields and
    /// an optional raw tail:
    /// <c>&lt;profile header, MSG_ID = 0&gt; [SYS_MSG_ID] fixed fields [tail] &lt;profile CRC, if any&gt;</c>.
    /// The length field, where the profile has one, counts the whole payload (1 + fixed + tail).
    /// The CRC is the profile's Fletcher-16 with the <em>system message's</em> magic bytes mixed
    /// in, and the sequence, system and component ids are the profile's own header fields, so
    /// system messages share the sender's sequence space with its application frames.
    /// Some system messages carry a raw tail after their fixed fields (ping padding, link-test
    /// data, RPC payloads). A tail needs a length field: on length-less profiles (Minimal) every
    /// system message is sent with an empty tail, and a reader sizes the frame from SYS_MSG_ID
    /// (1 + fixed size).
    /// </remarks>
    public static class SystemFrames
    {
        /// <summary>Application message id that carries system messages. Schemas cannot declare it.</summary>
        public const ushort SystemMsgId = 0;
        /// <summary>Largest tail accepted after a system message's fixed fields.</summary>
        public const int MaxTail = SfSystem.Constants.MAX_TAIL;

        /// <summary>System message ids that may carry a tail.</summary>
        public static readonly IReadOnlySet<ushort> TailMessages = new HashSet<ushort>
        {
            Ping.MsgId, Pong.MsgId, LinkTestData.MsgId, RpcRequest.MsgId, RpcResponse.MsgId,
        };

        /// <summary>
        /// Size limits and magic bytes of a system message (sizes exclude the SYS_MSG_ID byte).
        /// MinSize is the fixed size; Size also allows <see cref="MaxTail"/> for the messages that
        /// take a tail; BaseSize == Size so the CRC is never extension-split.
        /// </summary>
        public static MessageInfo? GetMessageInfo(int sysMsgId)
        {
            var info = MessageDefinitions.GetMessageInfo(sysMsgId);
            if (!info.HasValue) return null;
            int fixedSize = info.Value.Size;
            int largest = fixedSize + (TailMessages.Contains((ushort)sysMsgId) ? MaxTail : 0);
            return new MessageInfo(largest, info.Value.Magic1, info.Value.Magic2, largest, fixedSize);
        }

        /// <summary>
        /// Largest tail <paramref name="config"/> can carry after system message
        /// <paramref name="sysMsgId"/>: 0 when the message takes no tail or the profile has no
        /// length field, else min(<see cref="MaxTail"/>, max payload - 1 - fixed size).
        /// </summary>
        public static int TailLimit(ProfileConfig config, int sysMsgId)
        {
            var info = MessageDefinitions.GetMessageInfo(sysMsgId);
            if (!info.HasValue || !TailMessages.Contains((ushort)sysMsgId) || !config.HasLength) return 0;
            return Math.Max(0, Math.Min(MaxTail, config.MaxPayload - 1 - info.Value.Size));
        }

        /// <summary>
        /// Encode a system message (and its tail) as an id-0 frame of <paramref name="config"/>.
        /// Throws, never truncates, for an unknown message, a tail on a message that takes none or
        /// on a profile without a length field, and a tail over <see cref="TailLimit"/>.
        /// </summary>
        public static byte[] Encode(ProfileConfig config, IStructFrameMessage message, ReadOnlySpan<byte> tail = default,
                                    byte seq = 0, byte sysId = 0, byte compId = 0)
        {
            ushort sysMsgId = message.GetMsgId();
            var entry = MessageDefinitions.GetMessageEntry(sysMsgId);
            if (entry == null || entry.PayloadType != message.GetType())
            {
                throw new ArgumentException($"{message.GetType().Name} is not a system message", nameof(message));
            }
            if (tail.Length > 0)
            {
                if (!TailMessages.Contains(sysMsgId))
                {
                    throw new ArgumentException($"{entry.Name} does not take a tail", nameof(tail));
                }
                if (!config.HasLength)
                {
                    throw new ArgumentException(
                        $"profile {config.Name} has no length field, so it cannot carry a tail", nameof(tail));
                }
                int limit = TailLimit(config, sysMsgId);
                if (tail.Length > limit)
                {
                    throw new ArgumentOutOfRangeException(nameof(tail),
                        $"tail of {tail.Length} bytes exceeds the limit of {limit} for {entry.Name} on {config.Name}");
                }
            }
            byte[] fixedPart = message.Serialize();
            byte[] payload = new byte[1 + fixedPart.Length + tail.Length];
            payload[0] = (byte)sysMsgId;
            fixedPart.CopyTo(payload, 1);
            tail.CopyTo(payload.AsSpan(1 + fixedPart.Length));

            // BaseSize == payload length: the CRC is never extension-split.
            var (magic1, magic2) = message.GetMagicNumbers();
            var info = new MessageInfo(payload.Length, magic1, magic2, payload.Length);
            byte[] frame = new byte[config.Overhead + payload.Length];
            int written = new FrameEncoder(config).EncodeRaw(frame, 0, SystemMsgId, payload, seq, sysId, compId, 0, info);
            if (written != frame.Length)
            {
                throw new InvalidOperationException($"{entry.Name} does not fit a frame of {config.Name}");
            }
            return frame;
        }

        /// <summary>The message and tail of a valid system message returned by a reader (<see cref="FrameMsgInfo.IsSystem"/>).</summary>
        public static (IStructFrameMessage Message, byte[] Tail) Decode(FrameMsgInfo frame)
        {
            var info = MessageDefinitions.GetMessageInfo(frame.MsgId);
            if (!frame.Valid || !frame.IsSystem || !info.HasValue)
            {
                throw new ArgumentException($"not a valid system message (id 0x{frame.MsgId:X2})", nameof(frame));
            }
            var payload = frame.GetPayloadSpan();
            int fixedSize = info.Value.Size;
            if (payload.Length < fixedSize)
            {
                throw new ArgumentException("system message shorter than its fixed fields", nameof(frame));
            }
            var message = MessageDefinitions.Deserialize(frame.MsgId, payload.Slice(0, fixedSize).ToArray())!;
            return (message, payload.Slice(fixedSize).ToArray());
        }

        // ---------------------------------------------------------------------------------
        // Helpers shared by the parser and the readers
        // ---------------------------------------------------------------------------------

        /// <summary>
        /// Info of system message <paramref name="sysMsgId"/> when <paramref name="size"/> bytes
        /// (fixed fields plus tail) fit it, else null (unknown id, or a length outside the
        /// message's limits).
        /// </summary>
        internal static MessageInfo? MessageInfoForSize(int sysMsgId, int size)
        {
            var info = GetMessageInfo(sysMsgId);
            if (!info.HasValue || size < info.Value.MinSize || size > info.Value.Size) return null;
            return info;
        }

        /// <summary>
        /// True when the complete header of <paramref name="config"/> at
        /// <paramref name="offset"/> carries message id 0 (and package id 0).
        /// </summary>
        internal static bool IsSystemCandidate(ProfileConfig config, byte[] frame, int offset)
        {
            int hs = offset + config.HeaderSize;
            if (config.HasPkgId) return frame[hs - 2] == 0 && frame[hs - 1] == 0;
            return frame[hs - 1] == 0;
        }
    }
}
