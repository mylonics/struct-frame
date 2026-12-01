#nullable enable

using System;
using StructFrame;
using StructFrame.Profiles;

namespace StructFrame.Framing
{
    /// <summary>
    /// AccumulatingReader - Unified parser for buffer and byte-by-byte streaming input.
    /// </summary>
    public class AccumulatingReader
    {
        /// <summary>
        /// Parser state for streaming mode.
        /// </summary>
        public enum State
        {
            /// <summary>Reader is idle.</summary>
            Idle = 0,
            /// <summary>Looking for the first frame start byte.</summary>
            LookingForStart1,
            /// <summary>Looking for the second frame start byte.</summary>
            LookingForStart2,
            /// <summary>Collecting frame header bytes.</summary>
            CollectingHeader,
            /// <summary>Collecting frame payload bytes.</summary>
            CollectingPayload,
            /// <summary>Parsing a complete buffer.</summary>
            BufferMode
        }

        private readonly ProfileConfig _config;
        private readonly BufferParser _parser;
        private readonly Func<int, MessageInfo?>? _getMessageInfo;
        private readonly int _bufferSize;

        // Internal buffer for partial messages (stream mode and buffer-mode cross-chunk frames)
        private byte[] _internalBuffer;
        private int _internalDataLen;
        private int _expectedFrameSize;
        private State _state;

        // Buffer mode state
        private byte[]? _currentBuffer;
        private int _currentOffset;
        private int _currentSize;

        // How many bytes from _currentBuffer were appended into _internalBuffer by AddData.
        // Used in Next() to correctly advance _currentOffset after consuming a cross-chunk frame.
        private int _bytesAppendedToInternal;

        // Diagnostic counters (stream mode)
        private ParserDiagnostics _diagnostics;
        private byte _lastSeq;
        private bool _lastSeqValid;

        /// <summary>
        /// Return system messages (id-0 frames, <see cref="FrameMsgInfo.IsSystem"/>) from
        /// <see cref="Next"/> and <see cref="PushByte"/> instead of only counting them
        /// (<see cref="ParserDiagnostics.CntSystemFrames"/>). System messages share the
        /// profile's sequence space with application frames.
        /// </summary>
        public bool DeliverSystemFrames { get; set; }

        /// <summary>Creates a reader for the supplied profile.</summary>
        public AccumulatingReader(ProfileConfig config, int bufferSize = 1024, Func<int, MessageInfo?>? getMessageInfo = null)
        {
            _config = config;
            _bufferSize = bufferSize;
            _getMessageInfo = getMessageInfo;
            _parser = new BufferParser(config, getMessageInfo);
            _internalBuffer = new byte[bufferSize];
            _diagnostics = default;
            _lastSeq = 0;
            _lastSeqValid = false;
            Reset();
        }

        /// <summary>
        /// Reset the reader, clearing any partial message data.
        /// </summary>
        public void Reset()
        {
            _internalDataLen = 0;
            _expectedFrameSize = 0;
            _state = State.Idle;
            _currentBuffer = null;
            _currentOffset = 0;
            _currentSize = 0;
            _bytesAppendedToInternal = 0;
            _lastSeqValid = false;
        }

        /// <summary>
        /// Get a snapshot of the current diagnostic counters.
        /// </summary>
        public ParserDiagnostics Diagnostics => _diagnostics;

        /// <summary>
        /// Reset all diagnostic counters to zero.
        /// </summary>
        public void ResetDiagnostics()
        {
            _diagnostics = default;
        }

        /// <summary>
        /// Get current parser state.
        /// </summary>
        public State CurrentState => _state;

        // =========================================================================
        // Buffer Mode API
        // =========================================================================

        /// <summary>
        /// Add a new buffer of data to process.
        /// Note: The buffer is NOT copied. Ensure it remains valid until parsing is complete.
        /// </summary>
        public void AddData(byte[] buffer, int offset, int size)
        {
            _currentBuffer = buffer;
            _currentOffset = offset;
            _currentSize = offset + size;
            _bytesAppendedToInternal = 0;
            _state = State.BufferMode;

            // If we have partial data in the internal buffer, append new data to try to complete it.
            if (_internalDataLen > 0)
            {
                int spaceAvailable = _bufferSize - _internalDataLen;
                int bytesToCopy = Math.Min(size, spaceAvailable);

                Array.Copy(buffer, offset, _internalBuffer, _internalDataLen, bytesToCopy);
                _internalDataLen += bytesToCopy;
                _bytesAppendedToInternal = bytesToCopy;
            }
        }

        /// <summary>
        /// Add a new buffer of data to process (convenience overload).
        /// Note: The buffer is NOT copied. Ensure it remains valid until parsing is complete.
        /// </summary>
        public void AddData(byte[] buffer)
        {
            AddData(buffer, 0, buffer.Length);
        }

        /// <summary>
        /// Try to parse the next frame (buffer mode).
        /// Returns true while there is something to consume (a complete frame or a
        /// CRC-failed frame that the caller should inspect).
        /// </summary>
        public bool TryNext(out FrameMsgInfo result)
        {
            result = Next();
            return result.Valid || result.FrameSize > 0;
        }

        /// <summary>
        /// Parse the next frame (buffer mode).
        /// </summary>
        public FrameMsgInfo Next()
        {
            while (true)
            {
                var result = NextFrame();
                if (result.Valid)
                {
                    _diagnostics.CntValidFrames++;
                    if (result.IsSystem)
                    {
                        CountSystemFrame();
                        if (!DeliverSystemFrames) continue;
                    }
                    result.Diagnostics = _diagnostics;
                }
                return result;
            }
        }

        private void CountSystemFrame()
        {
            _diagnostics.CntSystemFrames++;
        }

        /// <summary>
        /// Count a complete frame that is skipped whole: a CRC failure, or a rejected system
        /// message (unknown SYS_MSG_ID or a length outside its limits).
        /// </summary>
        private void CountDroppedFrame(FrameMsgInfo result)
        {
            if (result.IsSystem && result.Status == FrameMsgStatus.SyncRecovery)
            {
                _diagnostics.CntSystemRejected++;
            }
            else if (_config.HasCrc)
            {
                _diagnostics.CntCrcFailures++;
            }
            _diagnostics.CntFailedBytes += result.FrameSize;
            _diagnostics.CntSyncRecoveries++;
        }

        private FrameMsgInfo Parse(byte[] buffer, int offset, int length)
        {
            return _parser.Parse(buffer, offset, length);
        }

        private FrameMsgInfo NextFrame()
        {
            if (_state != State.BufferMode)
                return FrameMsgInfo.Invalid;

            // --- Try to complete a partial message from the internal buffer ---
            if (_internalDataLen > 0)
            {
                if (_bytesAppendedToInternal == 0 && _currentSize > _currentOffset)
                {
                    // Full-wedge escape: new data arrived but nothing could be appended
                    // because the internal buffer is full. The buffered bytes can never
                    // complete — discard them so parsing continues from the current
                    // buffer instead of stalling forever.
                    _diagnostics.CntSyncRecoveries++;
                    _diagnostics.CntFailedBytes += _internalDataLen;
                    _internalDataLen = 0;
                }
                else if (_bytesAppendedToInternal == 0)
                {
                    // Partial was saved from the current buffer this cycle (or no new
                    // data arrived) — wait for more data before deciding anything.
                    return StatusResult(FrameMsgStatus.Collecting);
                }
                else
                {
                    var result = Parse(_internalBuffer, 0, _internalDataLen);

                    if (result.Status == FrameMsgStatus.WaitingForStart ||
                        (result.Status == FrameMsgStatus.Collecting &&
                         (_internalDataLen >= _bufferSize ||
                          ClaimsOversizeFrame(_internalBuffer, 0, _internalDataLen))))
                    {
                        // Garbage at the start of the internal buffer (byte 0 is not a
                        // valid start), or a frame that can never complete because its
                        // claimed size exceeds the internal buffer (still collecting with
                        // the buffer full). Scan forward for the next start-byte candidate
                        // and discard everything before it — at least one byte,
                        // guaranteeing forward progress.
                        if (result.IsSystem && result.Status == FrameMsgStatus.WaitingForStart)
                        {
                            _diagnostics.CntSystemRejected++;
                        }
                        int searchLen = _internalDataLen - 1;
                        int found = (searchLen > 0 && _config.NumStartBytes > 0)
                            ? Array.IndexOf(_internalBuffer, _config.ComputedStartByte1, 1, searchLen)
                            : -1;
                        // No start bytes (e.g. IPC profile): discard one byte at a time so a
                        // single unknown msg_id doesn't drop the rest of the buffered data.
                        int discard = found > 0 ? found : (_config.NumStartBytes == 0 ? 1 : _internalDataLen);
                        // Bytes already in the internal buffer before this AddData appended to it.
                        int internalPrior = _internalDataLen - _bytesAppendedToInternal;
                        _diagnostics.CntSyncRecoveries++;
                        _diagnostics.CntFailedBytes += discard;
                        if (discard >= internalPrior)
                        {
                            // Nothing from earlier buffers is left: the rest of the internal buffer
                            // is a copy of the current buffer from (discard - internalPrior) on, so
                            // continue there. (Keeping the copy would lose track of where a frame
                            // completed from it ends in the current buffer.)
                            _currentOffset += discard - internalPrior;
                            _internalDataLen = 0;
                            _bytesAppendedToInternal = 0;
                        }
                        else
                        {
                            int keep = _internalDataLen - discard;
                            Array.Copy(_internalBuffer, discard, _internalBuffer, 0, keep);
                            _internalDataLen = keep;
                        }
                        return StatusResult(FrameMsgStatus.SyncRecovery, discard);
                    }

                    if (result.FrameSize > 0)
                    {
                        // Frame completed (valid, CRC-failed or a rejected system message). Advance
                        // _currentOffset past the bytes in the current buffer that formed the tail
                        // of this cross-chunk frame.
                        if (!result.Valid)
                        {
                            CountDroppedFrame(result);
                        }
                        RecordFrameDiagnostics(_internalBuffer, 0, result.Valid);
                        int internalPrior = _internalDataLen - _bytesAppendedToInternal;
                        int bytesFromCurrent = Math.Max(0, result.FrameSize - internalPrior);
                        _currentOffset += bytesFromCurrent;
                        _internalDataLen = 0;
                        _bytesAppendedToInternal = 0;
                        return AttachDiagnostics(result);
                    }

                    if (result.Status == FrameMsgStatus.Collecting)
                    {
                        // Still incomplete — need more data from a future AddData call.
                        return StatusResult(FrameMsgStatus.Collecting);
                    }

                    // Any other failure: drop partial and fall through to current-buffer parse.
                    _internalDataLen = 0;
                    _bytesAppendedToInternal = 0;
                }
            }

            // --- Parse from current buffer ---
            if (_currentBuffer == null || _currentOffset >= _currentSize)
                return FrameMsgInfo.Invalid;

            var parseResult = Parse(_currentBuffer, _currentOffset, _currentSize - _currentOffset);

            if (parseResult.Status == FrameMsgStatus.WaitingForStart)
            {
                // Garbage at current offset. Scan forward for the next start-byte candidate.
                if (parseResult.IsSystem)
                {
                    _diagnostics.CntSystemRejected++;
                }
                int oldOffset = _currentOffset;
                int searchFrom = _currentOffset + 1;
                int searchLen = _currentSize - searchFrom;
                int skip = searchLen > 0
                    ? FindStartByteOffset(_currentBuffer, searchFrom, searchLen)
                    : searchLen;
                int delta = skip < searchLen ? skip : searchLen;
                _currentOffset = searchFrom + delta;
                int advanced = _currentOffset - oldOffset;   // >= 1
                _diagnostics.CntSyncRecoveries++;
                _diagnostics.CntFailedBytes += advanced;
                return StatusResult(FrameMsgStatus.SyncRecovery, advanced);
            }

            if (parseResult.FrameSize > 0)
            {
                // Complete frame with a bad CRC (or a rejected system message): count it, skip it.
                if (!parseResult.Valid)
                {
                    CountDroppedFrame(parseResult);
                }
                RecordFrameDiagnostics(_currentBuffer, _currentOffset, parseResult.Valid);
                _currentOffset += parseResult.FrameSize;
                return AttachDiagnostics(parseResult);
            }

            // A header that claims a frame larger than the internal buffer can never complete
            // (typically a corrupted length field): resync past its start byte now rather than
            // buffering good data behind it.
            if (parseResult.Status == FrameMsgStatus.Collecting && _config.NumStartBytes > 0 &&
                ClaimsOversizeFrame(_currentBuffer, _currentOffset, _currentSize - _currentOffset))
            {
                int oldOffset = _currentOffset;
                int searchFrom = _currentOffset + 1;
                int searchLen = _currentSize - searchFrom;
                int skip = searchLen > 0
                    ? FindStartByteOffset(_currentBuffer, searchFrom, searchLen)
                    : searchLen;
                _currentOffset = searchFrom + (skip < searchLen ? skip : searchLen);
                int advanced = _currentOffset - oldOffset;
                _diagnostics.CntSyncRecoveries++;
                _diagnostics.CntFailedBytes += advanced;
                return StatusResult(FrameMsgStatus.SyncRecovery, advanced);
            }

            // Parse returned no frame — tail of buffer is a partial frame.
            int remaining = _currentSize - _currentOffset;
            if (remaining > 0 && parseResult.Status == FrameMsgStatus.Collecting)
            {
                if (remaining < _bufferSize)
                {
                    Array.Copy(_currentBuffer, _currentOffset, _internalBuffer, 0, remaining);
                    _internalDataLen = remaining;
                    _bytesAppendedToInternal = 0;
                    _currentOffset = _currentSize;
                }
                else
                {
                    // Partial too large to buffer — discard.
                    _diagnostics.CntSyncRecoveries++;
                    _diagnostics.CntFailedBytes += remaining;
                    _currentOffset = _currentSize;
                }
            }

            return AttachDiagnostics(FrameMsgInfo.Invalid);
        }

        /// <summary>
        /// True when the header at <paramref name="offset"/> claims a frame that cannot fit in the
        /// internal buffer (typically a corrupted length field). Only profiles with a length field
        /// carry such a claim.
        /// </summary>
        private bool ClaimsOversizeFrame(byte[] data, int offset, int length)
        {
            if (!_config.HasLength || length < _config.HeaderSize) return false;
            int off = offset + _config.NumStartBytes;
            if (_config.HasSeq) off++;
            if (_config.HasSysId) off++;
            if (_config.HasCompId) off++;
            int payloadLen = _config.LengthBytes == 1 ? data[off] : data[off] | (data[off + 1] << 8);
            return _config.Overhead + payloadLen > _bufferSize;
        }

        /// <summary>
        /// Check if there might be more data to parse (buffer mode only).
        /// </summary>
        public bool HasMore
        {
            get
            {
                if (_state != State.BufferMode) return false;
                return (_internalDataLen > 0) || (_currentBuffer != null && _currentOffset < _currentSize);
            }
        }

        /// <summary>
        /// True if an incomplete (partial) frame is buffered awaiting more data via AddData().
        /// Distinguishes "drained" (HasPartial == false) from "waiting for more data".
        /// </summary>
        public bool HasPartial => _internalDataLen > 0;

        /// <summary>
        /// Number of bytes held for a partial frame awaiting completion (0 if none).
        /// </summary>
        public int PartialSize => _internalDataLen;

        // =========================================================================
        // Stream Mode API
        // =========================================================================

        /// <summary>
        /// Push a single byte for parsing (stream mode).
        /// </summary>
        public FrameMsgInfo PushByte(byte b)
        {
            var result = PushByteInner(b);
            if (result.Valid)
            {
                _diagnostics.CntValidFrames++;
                if (result.IsSystem)
                {
                    CountSystemFrame();
                    if (!DeliverSystemFrames) return StatusResult(FrameMsgStatus.WaitingForStart);
                    result.Diagnostics = _diagnostics;
                }
                else if (result.Diagnostics.HasValue)
                {
                    result.Diagnostics = _diagnostics;
                }
            }
            return result;
        }

        private FrameMsgInfo PushByteInner(byte b)
        {
            if (_state == State.Idle || _state == State.BufferMode)
            {
                _state = State.LookingForStart1;
                _internalDataLen = 0;
                _expectedFrameSize = 0;
            }

            switch (_state)
            {
                case State.LookingForStart1:
                    return HandleLookingForStart1(b);
                case State.LookingForStart2:
                    return HandleLookingForStart2(b);
                case State.CollectingHeader:
                    return HandleCollectingHeader(b);
                case State.CollectingPayload:
                    return HandleCollectingPayload(b);
                default:
                    _state = State.LookingForStart1;
                    return AttachDiagnostics(FrameMsgInfo.Invalid);
            }
        }

        private FrameMsgInfo HandleLookingForStart1(byte b)
        {
            if (_config.NumStartBytes == 0)
            {
                _internalBuffer[0] = b;
                _internalDataLen = 1;

                if (!_config.HasLength && !_config.HasCrc)
                {
                    return SizeMinimalFrame();
                }
                else
                {
                    _state = State.CollectingHeader;
                }
            }
            else
            {
                if (b == _config.ComputedStartByte1)
                {
                    _internalBuffer[0] = b;
                    _internalDataLen = 1;

                    if (_config.NumStartBytes == 1)
                    {
                        _state = State.CollectingHeader;
                    }
                    else
                    {
                        _state = State.LookingForStart2;
                    }
                }
            }
            return StatusResult(_state == State.LookingForStart1
                ? FrameMsgStatus.WaitingForStart
                : FrameMsgStatus.Collecting);
        }

        private FrameMsgInfo HandleLookingForStart2(byte b)
        {
            if (b == _config.ComputedStartByte2)
            {
                _internalBuffer[_internalDataLen++] = b;
                _state = State.CollectingHeader;
            }
            else if (b == _config.ComputedStartByte1)
            {
                _internalBuffer[0] = b;
                _internalDataLen = 1;
            }
            else
            {
                _diagnostics.CntSyncRecoveries++;
                _diagnostics.CntFailedBytes += _internalDataLen + 1;
                _state = State.LookingForStart1;
                _internalDataLen = 0;
                return StatusResult(FrameMsgStatus.SyncRecovery);
            }
            return StatusResult(FrameMsgStatus.Collecting);
        }

        private FrameMsgInfo HandleCollectingHeader(byte b)
        {
            if (_internalDataLen >= _bufferSize)
            {
                _diagnostics.CntSyncRecoveries++;
                _diagnostics.CntFailedBytes += _internalDataLen + 1;
                _state = State.LookingForStart1;
                _internalDataLen = 0;
                return StatusResult(FrameMsgStatus.SyncRecovery);
            }

            _internalBuffer[_internalDataLen++] = b;

            if (_internalDataLen >= _config.HeaderSize)
            {
                if (!_config.HasLength && !_config.HasCrc)
                {
                    return SizeMinimalFrame();
                }
                else
                {
                    int lenOffset = _config.NumStartBytes;
                    if (_config.HasSeq) lenOffset++;
                    if (_config.HasSysId) lenOffset++;
                    if (_config.HasCompId) lenOffset++;

                    int payloadLen = 0;
                    if (_config.HasLength)
                    {
                        if (_config.LengthBytes == 1)
                        {
                            payloadLen = _internalBuffer[lenOffset];
                        }
                        else
                        {
                            payloadLen = _internalBuffer[lenOffset] | (_internalBuffer[lenOffset + 1] << 8);
                        }
                    }

                    // Only count as a length error when the payload is definitively out of
                    // range: strictly below BaseSize (can't even fill the non-variable fields)
                    // or strictly above MaxSize. Variable messages legitimately sit anywhere
                    // in [BaseSize, MaxSize], so those must NOT increment the counter. A system
                    // message's length is checked once it is complete (CntSystemRejected).
                    if (_config.HasLength && _getMessageInfo != null &&
                        !SystemFrames.IsSystemCandidate(_config, _internalBuffer, 0))
                    {
                        int fullMsgId = 0;
                        if (_config.HasPkgId)
                        {
                            fullMsgId = _internalBuffer[_config.HeaderSize - 2] << 8;
                        }
                        fullMsgId |= _internalBuffer[_config.HeaderSize - 1];
                        var info = _getMessageInfo(fullMsgId);
                        // Valid frames may carry anywhere from MinSize (variable messages /
                        // truncated extensions) up to Size bytes — only count outside that range.
                        if (info.HasValue &&
                            (payloadLen > info.Value.Size || payloadLen < info.Value.MinSize))
                        {
                            _diagnostics.CntLenErrors++;
                        }
                    }

                    _expectedFrameSize = _config.Overhead + payloadLen;

                    if (_expectedFrameSize > _bufferSize)
                    {
                        _diagnostics.CntSyncRecoveries++;
                        _diagnostics.CntFailedBytes += _internalDataLen;
                        _state = State.LookingForStart1;
                        _internalDataLen = 0;
                        return StatusResult(FrameMsgStatus.SyncRecovery);
                    }

                    if (_internalDataLen >= _expectedFrameSize)
                    {
                        return ValidateAndReturn();
                    }

                    _state = State.CollectingPayload;
                }
            }

            return StatusResult(FrameMsgStatus.Collecting);
        }

        private FrameMsgInfo HandleCollectingPayload(byte b)
        {
            if (_internalDataLen >= _bufferSize)
            {
                _diagnostics.CntSyncRecoveries++;
                _diagnostics.CntFailedBytes += _internalDataLen + 1;
                _state = State.LookingForStart1;
                _internalDataLen = 0;
                return StatusResult(FrameMsgStatus.SyncRecovery);
            }

            _internalBuffer[_internalDataLen++] = b;

            if (_internalDataLen >= _expectedFrameSize)
            {
                return ValidateAndReturn();
            }

            return StatusResult(FrameMsgStatus.Collecting);
        }

        /// <summary>
        /// Size the frame of a minimal profile once its message id is in. Message id 0 is a
        /// system message: one more byte (SYS_MSG_ID) gives the size (its fixed fields; without
        /// a length field there is no tail).
        /// </summary>
        private FrameMsgInfo SizeMinimalFrame()
        {
            int hs = _config.HeaderSize;
            byte msgId = _internalBuffer[hs - 1];
            int msgLen;
            if (msgId == SystemFrames.SystemMsgId)
            {
                if (_internalDataLen < hs + 1)
                {
                    _state = State.CollectingHeader;
                    return StatusResult(FrameMsgStatus.Collecting);
                }
                var sysInfo = SystemFrames.GetMessageInfo(_internalBuffer[hs]);
                if (!sysInfo.HasValue)
                {
                    _diagnostics.CntSystemRejected++;
                    return Resync();
                }
                msgLen = 1 + sysInfo.Value.MinSize;
            }
            else
            {
                var msgInfo = _getMessageInfo?.Invoke(msgId);
                if (!msgInfo.HasValue)
                {
                    return Resync();
                }
                msgLen = msgInfo.Value.Size;
            }

            _expectedFrameSize = hs + msgLen;
            if (_expectedFrameSize > _bufferSize)
            {
                return Resync();
            }
            if (_internalDataLen >= _expectedFrameSize)
            {
                return ValidateAndReturn();   // zero-length message
            }
            _state = State.CollectingPayload;
            return StatusResult(FrameMsgStatus.Collecting);
        }

        /// <summary>Discard the frame being collected and look for the next start (stream mode).</summary>
        private FrameMsgInfo Resync()
        {
            _diagnostics.CntSyncRecoveries++;
            _diagnostics.CntFailedBytes += _internalDataLen;
            _state = State.LookingForStart1;
            _internalDataLen = 0;
            return StatusResult(FrameMsgStatus.SyncRecovery);
        }

        private FrameMsgInfo ValidateAndReturn()
        {
            var result = Parse(_internalBuffer, 0, _internalDataLen);

            _state = State.LookingForStart1;
            _internalDataLen = 0;
            _expectedFrameSize = 0;

            if (result.Valid)
            {
                // Check for a sequence gap (profiles that carry a sequence number). System
                // messages share the sequence space of application frames.
                if (_config.HasSeq)
                {
                    byte seq = _internalBuffer[_config.NumStartBytes];
                    if (_lastSeqValid)
                    {
                        byte expectedSeq = (byte)((_lastSeq + 1) & 0xFF);
                        if (seq != expectedSeq)
                        {
                            _diagnostics.CntSeqGaps++;
                        }
                    }
                    _lastSeq = seq;
                    _lastSeqValid = true;
                }
            }
            else
            {
                // Invalid frame: a CRC failure or a rejected system message (which keeps its
                // SyncRecovery status).
                if (!(result.IsSystem && result.Status == FrameMsgStatus.SyncRecovery))
                {
                    result.Status = _config.HasCrc ? FrameMsgStatus.CrcFailure : FrameMsgStatus.SyncRecovery;
                }
                CountDroppedFrame(result);
            }

            if (result.FrameSize > 0)
            {
                result.FrameData = _internalBuffer.AsMemory(0, result.FrameSize);
            }

            return AttachDiagnostics(result);
        }

        // Returns the offset (relative to `start`) of the first candidate start byte,
        // or `length` if none is found.
        private int FindStartByteOffset(byte[] buf, int start, int length)
        {
            if (length <= 0) return length;
            // No start bytes (e.g. IPC profile): resync one byte at a time so a
            // single unknown msg_id doesn't discard the rest of the buffer.
            if (_config.NumStartBytes == 0) return 0;
            int found = Array.IndexOf(buf, _config.ComputedStartByte1, start, length);
            return found >= 0 ? found - start : length;
        }

        // Record per-frame diagnostics for a complete frame consumed in buffer mode,
        // matching the stream-mode (PushByte) counter semantics:
        //  - CntLenErrors when the header length is outside [MinSize, Size]
        //  - CntSeqGaps on valid frames (system messages included) for profiles that carry a
        //    sequence number
        // `frame`/`frameOffset` locate the first byte of the frame (start bytes included).
        private void RecordFrameDiagnostics(byte[]? frame, int frameOffset, bool valid)
        {
            if (frame == null) return;
            // A system message's length is checked when it is parsed (CntSystemRejected).
            if (_config.HasLength && _getMessageInfo != null &&
                !SystemFrames.IsSystemCandidate(_config, frame, frameOffset))
            {
                int lenOffset = frameOffset + _config.NumStartBytes;
                if (_config.HasSeq) lenOffset++;
                if (_config.HasSysId) lenOffset++;
                if (_config.HasCompId) lenOffset++;

                int payloadLen = _config.LengthBytes == 1
                    ? frame[lenOffset]
                    : frame[lenOffset] | (frame[lenOffset + 1] << 8);

                int fullMsgId = 0;
                if (_config.HasPkgId)
                {
                    fullMsgId = frame[frameOffset + _config.HeaderSize - 2] << 8;
                }
                fullMsgId |= frame[frameOffset + _config.HeaderSize - 1];
                var info = _getMessageInfo(fullMsgId);
                if (info.HasValue &&
                    (payloadLen > info.Value.Size || payloadLen < info.Value.MinSize))
                {
                    _diagnostics.CntLenErrors++;
                }
            }
            if (valid && _config.HasSeq)
            {
                byte seq = frame[frameOffset + _config.NumStartBytes];
                if (_lastSeqValid)
                {
                    byte expectedSeq = (byte)((_lastSeq + 1) & 0xFF);
                    if (seq != expectedSeq)
                    {
                        _diagnostics.CntSeqGaps++;
                    }
                }
                _lastSeq = seq;
                _lastSeqValid = true;
            }
        }

        private FrameMsgInfo StatusResult(FrameMsgStatus status, int frameSize = 0)
        {
            var r = FrameMsgInfo.Invalid;
            r.Status = status;
            r.FrameSize = frameSize;
            return AttachDiagnostics(r);
        }

        private FrameMsgInfo AttachDiagnostics(FrameMsgInfo result)
        {
            result.Diagnostics = _diagnostics;
            return result;
        }
    }

    /// <summary>
    /// Generic accumulating reader with compile-time profile selection.
    /// </summary>
    public class AccumulatingReader<TProfile> : AccumulatingReader where TProfile : struct, IProfileProvider
    {
        /// <summary>Creates a reader for the compile-time profile.</summary>
        public AccumulatingReader(int bufferSize = 1024, Func<int, MessageInfo?>? getMessageInfo = null)
            : base(TProfile.Profile, bufferSize, getMessageInfo) { }
    }
}
