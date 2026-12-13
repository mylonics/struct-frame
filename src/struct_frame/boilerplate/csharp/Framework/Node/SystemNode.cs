#nullable enable

using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using StructFrame;
using StructFrame.Framing;
using StructFrame.Profiles;

namespace StructFrame.Node
{
    /// <summary>
    /// What a <see cref="SystemNode"/> knows about a node it hears heartbeats from.
    /// </summary>
    public sealed class Peer
    {
        /// <summary>System id of the peer (0 on profiles without one).</summary>
        public byte SysId { get; }
        /// <summary>Component id of the peer (0 on profiles without one).</summary>
        public byte CompId { get; }
        /// <summary>True while the peer's heartbeats arrive within k x its interval.</summary>
        public bool Up { get; internal set; }
        /// <summary>Time of the peer's last heartbeat (the <c>nowMs</c> it was fed at).</summary>
        public uint LastMs { get; internal set; }
        /// <summary>Counter of the peer's last heartbeat.</summary>
        public uint Counter { get; internal set; }
        /// <summary>Uptime of the peer's last heartbeat.</summary>
        public uint UptimeMs { get; internal set; }
        /// <summary>Heartbeat interval the peer advertises (0 = never times out).</summary>
        public ushort IntervalMs { get; internal set; }
        /// <summary>The peer's NodeState.</summary>
        public byte State { get; internal set; }
        /// <summary>The peer's wire hash (0 when unknown).</summary>
        public uint WireHash { get; internal set; }
        /// <summary>The peer's application-defined node type.</summary>
        public byte NodeType { get; internal set; }
        /// <summary>The peer's capability bits.</summary>
        public byte Flags { get; internal set; }
        /// <summary>The peer's system-message protocol version.</summary>
        public byte ProtocolVersion { get; internal set; }
        /// <summary>Heartbeats missed while the peer was up (from counter gaps; wraps).</summary>
        public uint Lost { get; internal set; }
        /// <summary>The last LinkStats the peer sent, or null.</summary>
        public SfSystem.LinkStats? LastLinkStats { get; internal set; }

        /// <summary>Creates the record of peer (<paramref name="sysId"/>, <paramref name="compId"/>).</summary>
        public Peer(byte sysId, byte compId)
        {
            SysId = sysId;
            CompId = compId;
        }
    }

    /// <summary>
    /// Callbacks of a <see cref="SystemNode"/>. Assign the ones you need; each receives the Peer first.
    /// </summary>
    public sealed class NodeEvents
    {
        /// <summary>A peer was heard for the first time, or again after it went down.</summary>
        public Action<Peer>? OnPeerUp { get; set; }
        /// <summary>A peer's heartbeats stopped for more than k x its interval.</summary>
        public Action<Peer>? OnPeerDown { get; set; }
        /// <summary>A peer's counter or uptime went backwards.</summary>
        public Action<Peer>? OnRestart { get; set; }
        /// <summary>A peer's state changed: (peer, old state).</summary>
        public Action<Peer, byte>? OnStateChange { get; set; }
        /// <summary>A peer's wire hash differs from this node's: (peer, their hash).</summary>
        public Action<Peer, uint>? OnSchemaMismatch { get; set; }
        /// <summary>A known peer sent LinkStats.</summary>
        public Action<Peer, SfSystem.LinkStats>? OnLinkStats { get; set; }
    }

    /// <summary>
    /// Heartbeat service settings. <see cref="Enabled"/> controls sending only; peers are always tracked.
    /// </summary>
    public sealed class HeartbeatConfig
    {
        /// <summary>Send heartbeats from <see cref="SystemNode.Poll"/> (default false).</summary>
        public bool Enabled { get; set; }
        /// <summary>Heartbeat period in milliseconds (default 1000).</summary>
        public ushort IntervalMs { get; set; } = 1000;
        /// <summary>Application-defined node type reported in heartbeats.</summary>
        public byte NodeType { get; set; }
        /// <summary>Send LinkStats after every Nth heartbeat (0 = off).</summary>
        public uint StatsEvery { get; set; }
        /// <summary>A peer is down after k x its advertised interval (default 3).</summary>
        public uint TimeoutFactor { get; set; } = 3;
    }

    /// <summary>
    /// Reader diagnostics plus the node's own counters (a snapshot).
    /// </summary>
    public sealed class NodeDiagnostics
    {
        /// <summary>Complete frames received with a bad CRC.</summary>
        public int CntCrcFailures { get; }
        /// <summary>Times the reader discarded bytes and re-searched for a frame start.</summary>
        public int CntSyncRecoveries { get; }
        /// <summary>Bytes discarded by resyncs.</summary>
        public int CntFailedBytes { get; }
        /// <summary>Frames whose length field does not match the message size.</summary>
        public int CntLenErrors { get; }
        /// <summary>Sequence gaps (profiles with a sequence field).</summary>
        public int CntSeqGaps { get; }
        /// <summary>Valid system messages received.</summary>
        public int CntSystemFrames { get; }
        /// <summary>Id-0 frames rejected (unknown SYS_MSG_ID or bad length).</summary>
        public int CntSystemRejected { get; }
        /// <summary>Valid frames the reader produced (application and system).</summary>
        public int CntValidFrames { get; }
        /// <summary>Bytes given to <see cref="SystemNode.Feed(byte[], uint)"/>.</summary>
        public ulong RxBytes { get; }
        /// <summary>Valid frames received (application and system).</summary>
        public ulong RxFrames { get; }
        /// <summary>Bytes of the frames written.</summary>
        public ulong TxBytes { get; }
        /// <summary>Frames written.</summary>
        public ulong TxFrames { get; }
        /// <summary>Heartbeats of new peers ignored because the peer table was full.</summary>
        public ulong PeersDropped { get; }

        internal NodeDiagnostics(ParserDiagnostics reader, ulong rxBytes, ulong rxFrames, ulong txBytes,
                                 ulong txFrames, ulong peersDropped)
        {
            CntCrcFailures = reader.CntCrcFailures;
            CntSyncRecoveries = reader.CntSyncRecoveries;
            CntFailedBytes = reader.CntFailedBytes;
            CntLenErrors = reader.CntLenErrors;
            CntSeqGaps = reader.CntSeqGaps;
            CntSystemFrames = reader.CntSystemFrames;
            CntSystemRejected = reader.CntSystemRejected;
            CntValidFrames = reader.CntValidFrames;
            RxBytes = rxBytes;
            RxFrames = rxFrames;
            TxBytes = txBytes;
            TxFrames = txFrames;
            PeersDropped = peersDropped;
        }
    }

    /// <summary>
    /// Handler of a system message other than Heartbeat and LinkStats (see <see cref="SystemNode.Register"/>).
    /// </summary>
    /// <param name="frame">The received frame (<see cref="FrameMsgInfo.IsSystem"/>).</param>
    /// <param name="message">The decoded fixed fields.</param>
    /// <param name="tail">The raw tail after the fixed fields (may be empty).</param>
    /// <param name="nowMs">The time the frame was fed at.</param>
    public delegate void SystemMessageHandler(FrameMsgInfo frame, IStructFrameMessage message, byte[] tail, uint nowMs);

    /// <summary>
    /// SystemNode: one endpoint of a struct-frame link, with the heartbeat service.
    /// </summary>
    /// <remarks>
    /// The node is sans-IO. It owns a frame reader (system messages delivered), the transmit
    /// sequence counter and the node's (SysId, CompId); the application gives it received bytes
    /// (<see cref="Feed(byte[], uint)"/>), drives its timers (<see cref="Poll"/>) and supplies a
    /// write callback that returns false when the link would block. The node never reads a clock:
    /// every call takes the time in milliseconds, and all time and counter arithmetic is wrap-safe
    /// u32 (<see cref="U32Diff"/>), so a 32-bit tick counter works.
    /// Application frames pass through Feed; system messages go to the node's services. The
    /// heartbeat service sends Heartbeat (and optionally LinkStats) every IntervalMs once enabled,
    /// and tracks the heartbeats of the peers it hears whether or not it sends its own. The
    /// behaviour is specified in conformance section 9.5; every runtime implements it identically
    /// and tests/test_node_cross_lang.py compares them.
    /// </remarks>
    public sealed class SystemNode
    {
        private readonly AccumulatingReader _reader;
        private readonly FrameEncoder _encoder;
        private readonly Func<byte[], bool> _write;
        private readonly List<Peer> _peers = new List<Peer>();
        // Handlers of other system messages, by SYS_MSG_ID, with the capability bits they add.
        private readonly Dictionary<ushort, (SystemMessageHandler Handler, byte Capability)> _handlers =
            new Dictionary<ushort, (SystemMessageHandler Handler, byte Capability)>();
        // The services' timer callbacks, run by Poll after the heartbeat.
        private readonly List<Action<uint>> _pollers = new List<Action<uint>>();
        private byte _txSeq;
        private ulong _txFrames;
        private ulong _txBytes;
        private ulong _rxFrames;
        private ulong _rxBytes;
        private ulong _peersDropped;
        private bool _started;
        private uint _startMs;
        private uint _hbCounter;
        private uint _hbNext;

        /// <summary>Signed <c>a - b</c> of two u32 values (times or counters that may have wrapped).</summary>
        public static int U32Diff(uint a, uint b) => unchecked((int)(a - b));

        /// <summary>Creates a node on <paramref name="config"/>.</summary>
        /// <param name="config">The link's profile.</param>
        /// <param name="getMessageInfo">Application message info lookup for the reader.</param>
        /// <param name="write">Writes a frame; returns false when the link would block.</param>
        /// <param name="sysId">This node's system id.</param>
        /// <param name="compId">This node's component id.</param>
        /// <param name="wireHash">This node's wire hash (0 when unknown).</param>
        /// <param name="maxPeers">Capacity of the peer table.</param>
        /// <param name="bufferSize">Size of the reader's internal buffer.</param>
        /// <param name="heartbeat">Heartbeat settings (default: sending off).</param>
        public SystemNode(ProfileConfig config, Func<int, MessageInfo?>? getMessageInfo, Func<byte[], bool> write,
                          byte sysId = 0, byte compId = 0, uint wireHash = 0, int maxPeers = 16,
                          int bufferSize = 2048, HeartbeatConfig? heartbeat = null)
        {
            Config = config;
            SysId = sysId;
            CompId = compId;
            WireHash = wireHash;
            Heartbeat = heartbeat ?? new HeartbeatConfig();
            State = SfSystem.NodeState.BOOT;
            MaxPeers = maxPeers;
            _write = write;
            _reader = new AccumulatingReader(config, bufferSize, getMessageInfo) { DeliverSystemFrames = true };
            _encoder = new FrameEncoder(config);
        }

        /// <summary>The link's profile.</summary>
        public ProfileConfig Config { get; }
        /// <summary>This node's system id (header field of every frame it sends).</summary>
        public byte SysId { get; set; }
        /// <summary>This node's component id (header field of every frame it sends).</summary>
        public byte CompId { get; set; }
        /// <summary>This node's wire hash, reported in heartbeats (0 when unknown).</summary>
        public uint WireHash { get; set; }
        /// <summary>Heartbeat service settings.</summary>
        public HeartbeatConfig Heartbeat { get; }
        /// <summary>This node's state, reported in heartbeats.</summary>
        public SfSystem.NodeState State { get; set; }
        /// <summary>Event callbacks.</summary>
        public NodeEvents Events { get; } = new NodeEvents();
        /// <summary>Peers heard, in the order they were first heard.</summary>
        public IReadOnlyList<Peer> Peers => _peers;
        /// <summary>Capacity of the peer table.</summary>
        public int MaxPeers { get; }
        /// <summary>
        /// Answer Pings for this node with a Pong (conformance section 9.6; default true). The
        /// responder reads no clock. A handler registered for Ping replaces it.
        /// </summary>
        public bool RespondToPing { get; set; } = true;

        // The node's reader, for an owner that shares it (the SDK resets it on close).
        internal AccumulatingReader Reader => _reader;

        // -- identity and capabilities ---------------------------------------------------------

        /// <summary>Capability bits of this node's heartbeat (set by the services it runs).</summary>
        public byte Capabilities
        {
            get
            {
                int caps = 0;
                if (Heartbeat.StatsEvery > 0) caps |= (int)SfSystem.Capability.LINK_STATS;
                foreach (var entry in _handlers.Values) caps |= entry.Capability;
                return (byte)caps;
            }
        }

        /// <summary>True when a message for (<paramref name="targetSys"/>, <paramref name="targetComp"/>) is for this node; 0 is a wildcard.</summary>
        public bool AddressedToMe(byte targetSys, byte targetComp) =>
            (targetSys == 0 || targetSys == SysId) && (targetComp == 0 || targetComp == CompId);

        /// <summary>
        /// Route system message <paramref name="sysMsgId"/> to <paramref name="handler"/> (replacing
        /// an earlier handler of that id); <paramref name="capability"/> is added to the heartbeat flags.
        /// </summary>
        public void Register(ushort sysMsgId, SystemMessageHandler handler, byte capability = 0)
        {
            _handlers[sysMsgId] = (handler, capability);
        }

        /// <summary>Call <paramref name="poller"/>(nowMs) from every <see cref="Poll"/>, after the heartbeat.</summary>
        public void AddPoller(Action<uint> poller)
        {
            _pollers.Add(poller);
        }

        // -- transmit -------------------------------------------------------------------------

        private bool Emit(byte[] frame)
        {
            if (!_write(frame)) return false;
            _txSeq = unchecked((byte)(_txSeq + 1));
            _txFrames++;
            _txBytes += (ulong)frame.Length;
            return true;
        }

        /// <summary>
        /// Send an application message; it shares the transmit sequence with system messages.
        /// Returns false (and uses no sequence number) when the write would block.
        /// </summary>
        public bool Send(IStructFrameMessage message, byte? seq = null)
        {
            // FrameEncoder.Encode serializes the same way (MaxSize form on length-less profiles).
            int payloadLen = Config.HasLength ? message.Serialize().Length : message.SerializeMaxSize().Length;
            byte[] frame = new byte[Config.Overhead + payloadLen];
            int written = _encoder.Encode(frame, 0, message, seq ?? _txSeq, SysId, CompId);
            if (written != frame.Length)
            {
                throw new InvalidOperationException($"message {message.GetMsgId()} does not fit a frame of {Config.Name}");
            }
            return Emit(frame);
        }

        /// <summary>Send a system message (an id-0 frame of the node's profile).</summary>
        public bool SendSystem(IStructFrameMessage message, ReadOnlySpan<byte> tail = default)
        {
            byte[] frame = SystemFrames.Encode(Config, message, tail, _txSeq, SysId, CompId);
            return Emit(frame);
        }

        // -- receive --------------------------------------------------------------------------

        /// <summary>Process received bytes; returns the application frames they completed.</summary>
        public List<FrameMsgInfo> Feed(byte[] data, uint nowMs) => Feed(data, 0, data.Length, nowMs);

        /// <summary>
        /// Process <paramref name="count"/> received bytes of <paramref name="data"/>; returns the
        /// application frames they completed. Each returned frame owns a copy of its payload.
        /// </summary>
        public List<FrameMsgInfo> Feed(byte[] data, int offset, int count, uint nowMs)
        {
            _rxBytes += (ulong)count;
            _reader.AddData(data, offset, count);
            var frames = new List<FrameMsgInfo>();
            while (_reader.TryNext(out FrameMsgInfo frame))
            {
                if (!frame.Valid) continue;
                _rxFrames++;
                if (frame.IsSystem)
                {
                    OnSystem(frame, nowMs);
                }
                else
                {
                    frames.Add(Own(frame));
                }
            }
            return frames;
        }

        // The reader's buffers are reused: give the caller its own copy of the frame, with
        // FrameData and MsgData both pointing into it (consumers such as the SDK re-derive the
        // payload from FrameData, so the two must stay consistent).
        private static FrameMsgInfo Own(FrameMsgInfo frame)
        {
            if (!frame.FrameData.IsEmpty &&
                MemoryMarshal.TryGetArray(frame.FrameData, out ArraySegment<byte> seg) &&
                ReferenceEquals(seg.Array, frame.MsgData) &&
                frame.MsgDataOffset >= seg.Offset &&
                frame.MsgDataOffset + frame.MsgLen <= seg.Offset + seg.Count)
            {
                int payloadOffset = frame.MsgDataOffset - seg.Offset;
                byte[] owned = frame.FrameData.ToArray();
                frame.FrameData = owned;
                frame.MsgData = owned;
                frame.MsgDataOffset = payloadOffset;
                return frame;
            }
            byte[] payload = frame.GetPayloadSpan().ToArray();
            frame.FrameData = frame.FrameData.ToArray();
            frame.MsgData = payload;
            frame.MsgDataOffset = 0;
            return frame;
        }

        private void OnSystem(FrameMsgInfo frame, uint nowMs)
        {
            if (!SfSystem.MessageDefinitions.GetMessageInfo(frame.MsgId).HasValue) return;
            var (message, tail) = SystemFrames.Decode(frame);
            if (frame.MsgId == SfSystem.Heartbeat.MsgId)
            {
                OnHeartbeat(frame.SysId, frame.CompId, (SfSystem.Heartbeat)message, nowMs);
            }
            else if (frame.MsgId == SfSystem.LinkStats.MsgId)
            {
                Peer? peer = Find(frame.SysId, frame.CompId);
                if (peer != null)
                {
                    var stats = (SfSystem.LinkStats)message;
                    peer.LastLinkStats = stats;
                    Events.OnLinkStats?.Invoke(peer, stats);
                }
            }
            else if (_handlers.TryGetValue(frame.MsgId, out var entry))
            {
                entry.Handler(frame, message, tail, nowMs);
            }
            else if (frame.MsgId == SfSystem.Ping.MsgId && RespondToPing)
            {
                AnswerPing((SfSystem.Ping)message, tail);
            }
        }

        // Answer a Ping for this node with a Pong echoing its time, sequence and padding (an empty
        // tail when the padding does not fit this profile's Pong).
        private void AnswerPing(SfSystem.Ping ping, byte[] tail)
        {
            if (!AddressedToMe(ping.TargetSys, ping.TargetComp)) return;
            int limit = SystemFrames.TailLimit(Config, SfSystem.Pong.MsgId);
            var pong = new SfSystem.Pong { TSendUs = ping.TSendUs, Seq = ping.Seq, MaxTail = (ushort)limit };
            SendSystem(pong, tail.Length <= limit ? tail : Array.Empty<byte>());
        }

        private Peer? Find(byte sysId, byte compId)
        {
            foreach (var peer in _peers)
            {
                if (peer.SysId == sysId && peer.CompId == compId) return peer;
            }
            return null;
        }

        private bool Mismatch(uint theirHash) => WireHash != 0 && theirHash != 0 && theirHash != WireHash;

        private void OnHeartbeat(byte sysId, byte compId, SfSystem.Heartbeat hb, uint nowMs)
        {
            Peer? peer = Find(sysId, compId);
            if (peer == null)
            {
                if (_peers.Count >= MaxPeers)
                {
                    _peersDropped++;
                    return;
                }
                peer = new Peer(sysId, compId);
                _peers.Add(peer);
                Record(peer, hb, nowMs);
                peer.Up = true;
                Events.OnPeerUp?.Invoke(peer);
                if (Mismatch(hb.WireHash)) Events.OnSchemaMismatch?.Invoke(peer, hb.WireHash);
                return;
            }
            bool restart = U32Diff(hb.Counter, peer.Counter) < 0 || U32Diff(hb.UptimeMs, peer.UptimeMs) < 0;
            if (!restart && peer.Up)
            {
                int missed = Math.Max(0, U32Diff(hb.Counter, peer.Counter) - 1);
                peer.Lost = unchecked(peer.Lost + (uint)missed);
            }
            byte oldState = peer.State;
            uint oldHash = peer.WireHash;
            Record(peer, hb, nowMs);
            if (restart) Events.OnRestart?.Invoke(peer);
            if (peer.State != oldState) Events.OnStateChange?.Invoke(peer, oldState);
            if (hb.WireHash != oldHash && Mismatch(hb.WireHash)) Events.OnSchemaMismatch?.Invoke(peer, hb.WireHash);
            if (!peer.Up)
            {
                peer.Up = true;
                Events.OnPeerUp?.Invoke(peer);
            }
        }

        private static void Record(Peer peer, SfSystem.Heartbeat hb, uint nowMs)
        {
            peer.LastMs = nowMs;
            peer.Counter = hb.Counter;
            peer.UptimeMs = hb.UptimeMs;
            peer.IntervalMs = hb.IntervalMs;
            peer.State = hb.State;
            peer.WireHash = hb.WireHash;
            peer.NodeType = hb.NodeType;
            peer.Flags = hb.Flags;
            peer.ProtocolVersion = hb.ProtocolVersion;
        }

        // -- timers ---------------------------------------------------------------------------

        /// <summary>Run the node's timers: peer timeouts, then the heartbeat, then the services' pollers.</summary>
        public void Poll(uint nowMs)
        {
            long k = Heartbeat.TimeoutFactor;
            foreach (var peer in _peers)
            {
                if (peer.Up && peer.IntervalMs != 0 && U32Diff(nowMs, peer.LastMs) > k * peer.IntervalMs)
                {
                    peer.Up = false;
                    Events.OnPeerDown?.Invoke(peer);
                }
            }
            PollHeartbeat(nowMs);
            foreach (Action<uint> poller in _pollers.ToArray()) poller(nowMs);
        }

        private void PollHeartbeat(uint nowMs)
        {
            HeartbeatConfig hb = Heartbeat;
            if (!hb.Enabled) return;
            if (!_started)
            {
                _started = true;
                _startMs = nowMs;
                _hbNext = nowMs;
            }
            int late = U32Diff(nowMs, _hbNext);
            if (late < 0) return;
            SendHeartbeat(nowMs);
            if (late >= hb.IntervalMs)
            {
                _hbNext = unchecked(nowMs + hb.IntervalMs);   // no burst catch-up
            }
            else
            {
                _hbNext = unchecked(_hbNext + hb.IntervalMs);
            }
        }

        private void SendHeartbeat(uint nowMs)
        {
            HeartbeatConfig hb = Heartbeat;
            uint counter = _hbCounter;
            _hbCounter = unchecked(counter + 1);   // a skipped heartbeat still uses its number
            SendSystem(new SfSystem.Heartbeat
            {
                UptimeMs = unchecked(nowMs - _startMs),
                Counter = counter,
                WireHash = WireHash,
                IntervalMs = hb.IntervalMs,
                ProtocolVersion = SfSystem.Constants.PROTOCOL_VERSION,
                NodeType = hb.NodeType,
                State = (byte)State,
                Flags = Capabilities,
            });
            if (hb.StatsEvery > 0 && counter % hb.StatsEvery == 0)
            {
                SendSystem(LinkStats());
            }
        }

        /// <summary>The node's link counters as a LinkStats message.</summary>
        public SfSystem.LinkStats LinkStats()
        {
            ParserDiagnostics d = _reader.Diagnostics;
            return new SfSystem.LinkStats
            {
                RxBytes = _rxBytes,
                TxBytes = _txBytes,
                RxFrames = unchecked((uint)_rxFrames),
                TxFrames = unchecked((uint)_txFrames),
                CrcFailures = unchecked((uint)d.CntCrcFailures),
                SyncRecoveries = unchecked((uint)d.CntSyncRecoveries),
                SeqGaps = unchecked((uint)d.CntSeqGaps),
                LenErrors = unchecked((uint)d.CntLenErrors),
            };
        }

        /// <summary>Reader diagnostics plus rx/tx and dropped-peer counters (a snapshot).</summary>
        public NodeDiagnostics Diagnostics =>
            new NodeDiagnostics(_reader.Diagnostics, _rxBytes, _rxFrames, _txBytes, _txFrames, _peersDropped);
    }
}
