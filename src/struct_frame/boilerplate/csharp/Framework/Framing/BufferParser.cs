#nullable enable

using System;
using StructFrame;
using StructFrame.Profiles;

namespace StructFrame.Framing
{
    /// <summary>
    /// Generic buffer parser for frames. A frame with message id 0 (and package id 0) is a
    /// system message (<see cref="SystemFrames"/>): a valid one is returned with
    /// <see cref="FrameMsgInfo.IsSystem"/> set, <see cref="FrameMsgInfo.MsgId"/> = its system
    /// message id and the payload starting after the SYS_MSG_ID byte. The message-info callback
    /// is never called for id 0.
    /// </summary>
    public class BufferParser
    {
        private readonly ProfileConfig _config;
        private readonly Func<int, MessageInfo?>? _getMessageInfo;

        /// <summary>Creates a parser for the supplied profile.</summary>
        public BufferParser(ProfileConfig config, Func<int, MessageInfo?>? getMessageInfo = null)
        {
            _config = config;
            _getMessageInfo = getMessageInfo;
        }

        /// <summary>
        /// Parse a frame from a buffer.
        /// </summary>
        public FrameMsgInfo Parse(byte[] buffer, int offset, int length)
        {
            if (_config.HasLength || _config.HasCrc)
            {
                return ParseWithCrc(buffer, offset, length);
            }
            else
            {
                return ParseMinimal(buffer, offset, length);
            }
        }

        private FrameMsgInfo ParseWithCrc(byte[] buffer, int offset, int length)
        {
            if (length < _config.Overhead)
            {
                return StatusInvalid(FrameMsgStatus.Collecting);
            }

            int idx = offset;

            // Verify start bytes
            if (_config.NumStartBytes >= 1)
            {
                if (buffer[idx++] != _config.ComputedStartByte1)
                {
                    return StatusInvalid(FrameMsgStatus.WaitingForStart);
                }
            }
            if (_config.NumStartBytes >= 2)
            {
                if (buffer[idx++] != _config.ComputedStartByte2)
                {
                    return StatusInvalid(FrameMsgStatus.WaitingForStart);
                }
            }

            int crcStart = idx;

            // Read optional fields before length
            byte seq = 0, sysId = 0, compId = 0;
            if (_config.HasSeq) seq = buffer[idx++];
            if (_config.HasSysId) sysId = buffer[idx++];
            if (_config.HasCompId) compId = buffer[idx++];

            // Read length field
            int msgLen = 0;
            if (_config.HasLength)
            {
                if (_config.LengthBytes == 1)
                {
                    msgLen = buffer[idx++];
                }
                else
                {
                    msgLen = buffer[idx] | (buffer[idx + 1] << 8);
                    idx += 2;
                }
            }

            // Read message ID
            ushort msgId = 0;
            byte pkgId = 0;
            if (_config.HasPkgId)
            {
                pkgId = buffer[idx++];
                msgId = (ushort)(pkgId << 8);
            }
            msgId |= buffer[idx++];

            // Verify total size
            int totalSize = _config.Overhead + msgLen;
            if (length < totalSize)
            {
                return StatusInvalid(FrameMsgStatus.Collecting);
            }

            // Message id 0 (package 0) carries a system message: the first payload byte is its
            // SYS_MSG_ID, which selects the magic bytes and the allowed length.
            MessageInfo? sysInfo = null;
            if (msgId == SystemFrames.SystemMsgId)
            {
                sysInfo = msgLen >= 1
                    ? SystemFrames.MessageInfoForSize(buffer[offset + _config.HeaderSize], msgLen - 1)
                    : null;
                if (!sysInfo.HasValue)
                {
                    // Rejected: dropped whole (the length field keeps the framing aligned).
                    var rejected = StatusInvalid(FrameMsgStatus.SyncRecovery);
                    rejected.IsSystem = true;
                    rejected.MsgLen = msgLen;
                    rejected.FrameSize = totalSize;
                    rejected.FrameData = buffer.AsMemory(offset, totalSize);
                    return rejected;
                }
            }

            // Verify CRC (extension-aware)
            if (_config.HasCrc)
            {
                int crcLen = totalSize - (crcStart - offset) - _config.FooterSize;
                byte magic1 = 0, magic2 = 0;
                int baseSize = msgLen;
                if (sysInfo.HasValue)
                {
                    magic1 = sysInfo.Value.Magic1;
                    magic2 = sysInfo.Value.Magic2;
                }
                else if (_getMessageInfo != null)
                {
                    var info = _getMessageInfo(msgId);
                    if (info.HasValue)
                    {
                        magic1 = info.Value.Magic1;
                        magic2 = info.Value.Magic2;
                        baseSize = info.Value.BaseSize;
                    }
                }
                FrameChecksum ck;
                if (_config.HasLength && baseSize < msgLen)
                {
                    int effectiveBase = crcLen - msgLen + baseSize;
                    ck = FrameBase.FletcherChecksumExt(buffer, crcStart, effectiveBase, crcLen, magic1, magic2);
                }
                else
                {
                    ck = FrameBase.FletcherChecksum(buffer, crcStart, crcLen, magic1, magic2);
                }
                if (ck.Byte1 != buffer[offset + totalSize - 2] || ck.Byte2 != buffer[offset + totalSize - 1])
                {
                    var failedResult = new FrameMsgInfo(false, msgId, msgLen, totalSize, buffer, offset + _config.HeaderSize)
                    {
                        FrameData = buffer.AsMemory(offset, totalSize),
                        Status = FrameMsgStatus.CrcFailure
                    };
                    failedResult.Seq = seq;
                    failedResult.SysId = sysId;
                    failedResult.CompId = compId;
                    failedResult.PkgId = pkgId;
                    return failedResult;
                }
            }

            // Extract message data (a system message's starts after its SYS_MSG_ID byte)
            int dataStart = offset + _config.HeaderSize;
            bool isSystem = sysInfo.HasValue;
            if (isSystem)
            {
                msgId = buffer[dataStart];
                dataStart++;
                msgLen--;
            }

            var result = new FrameMsgInfo(true, msgId, msgLen, totalSize, buffer, dataStart)
            {
                FrameData = buffer.AsMemory(offset, totalSize),
                IsSystem = isSystem
            };
            result.Seq = seq;
            result.SysId = sysId;
            result.CompId = compId;
            result.PkgId = pkgId;
            result.VariableEncoding = _config.HasLength;
            return result;
        }

        private FrameMsgInfo ParseMinimal(byte[] buffer, int offset, int length)
        {
            if (length < _config.HeaderSize)
            {
                return StatusInvalid(FrameMsgStatus.Collecting);
            }

            int idx = offset;

            // Verify start bytes
            if (_config.NumStartBytes >= 1)
            {
                if (buffer[idx++] != _config.ComputedStartByte1)
                {
                    return StatusInvalid(FrameMsgStatus.WaitingForStart);
                }
            }
            if (_config.NumStartBytes >= 2)
            {
                if (buffer[idx++] != _config.ComputedStartByte2)
                {
                    return StatusInvalid(FrameMsgStatus.WaitingForStart);
                }
            }

            // Read message ID
            byte msgId = buffer[idx];
            int dataStart = _config.HeaderSize;
            int msgLen;
            bool isSystem = false;

            if (msgId == SystemFrames.SystemMsgId)
            {
                // A system message: the next byte is its SYS_MSG_ID, which gives the size.
                // Without a length field there is no tail: the payload is exactly the fixed fields.
                if (length < dataStart + 1)
                {
                    return StatusInvalid(FrameMsgStatus.Collecting);
                }
                msgId = buffer[offset + dataStart];
                var sysInfo = SystemFrames.GetMessageInfo(msgId);
                if (!sysInfo.HasValue)
                {
                    var rejected = StatusInvalid(FrameMsgStatus.WaitingForStart);
                    rejected.IsSystem = true;
                    return rejected;
                }
                isSystem = true;
                msgLen = sysInfo.Value.MinSize;
                dataStart++;
            }
            else
            {
                // Get message length from callback. An unknown msg_id means this position is
                // not a frame start: report WaitingForStart so readers resync.
                var msgInfo = _getMessageInfo?.Invoke(msgId);
                if (!msgInfo.HasValue)
                {
                    return StatusInvalid(FrameMsgStatus.WaitingForStart);
                }
                msgLen = msgInfo.Value.Size;
            }

            int totalSize = dataStart + msgLen;
            if (length < totalSize)
            {
                return StatusInvalid(FrameMsgStatus.Collecting);
            }

            return new FrameMsgInfo(true, msgId, msgLen, totalSize, buffer, offset + dataStart)
            {
                FrameData = buffer.AsMemory(offset, totalSize),
                VariableEncoding = false,
                IsSystem = isSystem
            };
        }

        private static FrameMsgInfo StatusInvalid(FrameMsgStatus status)
        {
            var r = FrameMsgInfo.Invalid;
            r.Status = status;
            return r;
        }
    }

    /// <summary>
    /// Generic buffer parser with compile-time profile selection.
    /// </summary>
    public class BufferParser<TProfile> : BufferParser where TProfile : struct, IProfileProvider
    {
        /// <summary>Creates a parser for the compile-time profile.</summary>
        public BufferParser(Func<int, MessageInfo?>? getMessageInfo = null) : base(TProfile.Profile, getMessageInfo) { }
    }
}
