// Struct Frame SDK Client for C#
// High-level interface for sending and receiving framed messages
// Uses the unified FrameProfiles infrastructure for encoding/parsing

#nullable enable

using System;
using System.Buffers;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Channels;
using System.Threading.Tasks;
using StructFrame.Framing;
using StructFrame.Node;
using StructFrame.Profiles;

namespace StructFrame.Sdk
{
    /// <summary>
    /// Message handler delegate - receives deserialized messages
    /// </summary>
    public delegate void MessageHandler<T>(T message) where T : IStructFrameMessage<T>;

    /// <summary>
    /// Raw message handler delegate (for unregistered message types)
    /// </summary>
    public delegate void RawMessageHandler(FrameMsgInfo frame);

    /// <summary>
    /// The <see cref="SystemNode"/> an SDK owns (see <see cref="StructFrameSdkConfig.Node"/>).
    /// </summary>
    public sealed class SdkNodeConfig
    {
        /// <summary>This node's system id (written into frames on profiles that carry it).</summary>
        public byte SysId { get; set; }

        /// <summary>This node's component id (written into frames on profiles that carry it).</summary>
        public byte CompId { get; set; }

        /// <summary>Your schema's WIRE_HASH, reported in heartbeats (0 = unknown).</summary>
        public uint WireHash { get; set; }

        /// <summary>Heartbeat settings; sending is off unless <see cref="HeartbeatConfig.Enabled"/>.</summary>
        public HeartbeatConfig Heartbeat { get; set; } = new HeartbeatConfig();

        /// <summary>Size of the peer table.</summary>
        public int MaxPeers { get; set; } = 16;

        /// <summary>Milliseconds between the timer's <see cref="StructFrameSdk.Poll"/> calls.</summary>
        public int PollIntervalMs { get; set; } = 10;
    }

    /// <summary>
    /// Struct Frame SDK Configuration
    /// </summary>
    public class StructFrameSdkConfig
    {
        /// <summary>
        /// Transport layer for communication
        /// </summary>
        public ITransport Transport { get; }

        /// <summary>
        /// Profile configuration (e.g., Profiles.Standard, Profiles.Sensor)
        /// </summary>
        public ProfileConfig Profile { get; }

        /// <summary>
        /// Callback to get message info by ID. Required for:
        /// - CRC validation (provides magic numbers for checksum)
        /// - Minimal profiles (provides message size when no length field)
        /// Use the generated MessageDefinitions.GetMessageInfo method.
        /// </summary>
        public Func<int, MessageInfo?> GetMessageInfo { get; }

        /// <summary>
        /// Internal buffer size for the accumulating reader
        /// </summary>
        public int BufferSize { get; }

        /// <summary>
        /// Enable debug logging
        /// </summary>
        public bool Debug { get; }

        /// <summary>
        /// When true, messages are sent in strict FIFO order using an internal
        /// queue with a dedicated background consumer. When false (default),
        /// messages are sent directly through the transport — concurrent calls
        /// are safe but ordering is not guaranteed.
        /// </summary>
        public bool StrictOrdering { get; }

        /// <summary>
        /// Own a <see cref="SystemNode"/> with these settings (heartbeat, peers, shared transmit
        /// sequence). Null (default): no node, and the SDK behaves as without this option.
        /// </summary>
        public SdkNodeConfig? Node { get; set; }

        /// <summary>
        /// Create SDK configuration with required parameters
        /// </summary>
        /// <param name="transport">Transport layer for communication</param>
        /// <param name="getMessageInfo">Message info callback (use MessageDefinitions.GetMessageInfo)</param>
        /// <param name="profile">Profile configuration (default: Profiles.Standard)</param>
        /// <param name="bufferSize">Internal buffer size (default: 1024)</param>
        /// <param name="debug">Enable debug logging (default: false)</param>
        /// <param name="strictOrdering">Enforce strict FIFO send ordering (default: false)</param>
        public StructFrameSdkConfig(
            ITransport transport,
            Func<int, MessageInfo?> getMessageInfo,
            ProfileConfig? profile = null,
            int bufferSize = 1024,
            bool debug = false,
            bool strictOrdering = false)
        {
            Transport = transport ?? throw new ArgumentNullException(nameof(transport));
            GetMessageInfo = getMessageInfo ?? throw new ArgumentNullException(nameof(getMessageInfo));
            Profile = profile ?? StructFrame.Profiles.Profiles.Standard;
            BufferSize = bufferSize;
            Debug = debug;
            StrictOrdering = strictOrdering;
        }
    }

    /// <summary>
    /// Internal interface for type-erased handler invocation
    /// </summary>
    internal interface IMessageHandler
    {
        void Invoke(FrameMsgInfo frame);
    }

    /// <summary>
    /// Typed message handler wrapper - deserializes and invokes handler
    /// </summary>
    internal sealed class TypedMessageHandler<T> : IMessageHandler where T : IStructFrameMessage<T>, new()
    {
        private readonly MessageHandler<T> _handler;

        public TypedMessageHandler(MessageHandler<T> handler)
        {
            _handler = handler;
        }

        public void Invoke(FrameMsgInfo frame)
        {
            var message = T.Deserialize(frame);
            _handler(message);
        }
    }

    /// <summary>
    /// Main SDK Client - uses FrameProfiles infrastructure for encoding/parsing.
    /// <para>
    /// Thread-safety: <see cref="Subscribe{T}"/> and the returned unsubscribe action may
    /// be called from any thread. <see cref="SendAsync{T}(T, byte, byte, byte)"/> is thread-safe and re-entrant.
    /// Callbacks (<see cref="FrameReceived"/>, typed subscribers) are invoked on the
    /// transport's receive thread — do not block inside them.
    /// </para>
    /// </summary>
    public class StructFrameSdk : IDisposable
    {
        private readonly ITransport _transport;
        private readonly ProfileConfig _profile;
        private readonly FrameEncoder _encoder;
        private readonly AccumulatingReader _reader;
        private readonly Func<int, MessageInfo?> _getMessageInfo;
        private readonly bool _debug;
        // Copy-on-write handler arrays: Subscribe/Unsubscribe swap in a new array under lock,
        // so the hot receive path can read the array reference without allocating a snapshot.
        private readonly Dictionary<ushort, IMessageHandler[]> _messageHandlers;
        private readonly object _handlersLock = new object();
        private readonly int _bufferSize;
        private readonly bool _strictOrdering;

        // Transport event delegates kept as fields so they can be unsubscribed in Dispose.
        private readonly EventHandler<byte[]>? _onDataReceived;
        private readonly EventHandler<ReadOnlyMemory<byte>>? _onDataReceivedMemory;
        private readonly IBufferReceiveTransport? _bufferReceiveTransport;
        private readonly EventHandler<Exception> _onErrorOccurred;
        private readonly EventHandler _onConnectionClosed;

        // Optional SystemNode. Its reader is _reader; _nodeLock serializes the receive path, the
        // poll timer and sends through the node.
        private readonly SystemNode? _node;
        private readonly int _pollIntervalMs;
        private readonly object _nodeLock = new object();
        private readonly global::System.Diagnostics.Stopwatch _clock = global::System.Diagnostics.Stopwatch.StartNew();
        private Timer? _pollTimer;
        private (int Attempted, int Written) _lastWrite;

        // Send queue infrastructure (only used when StrictOrdering is enabled)
        private Channel<QueuedMessage>? _sendQueue;
        private CancellationTokenSource? _sendQueueCts;
        private Task? _sendQueueTask;

        /// <summary>
        /// A queued send operation: encoded frame data + completion signal.
        /// </summary>
        private readonly struct QueuedMessage
        {
            public readonly byte[] Data;
            public readonly TaskCompletionSource<SendResult> Completion;

            public QueuedMessage(byte[] data, TaskCompletionSource<SendResult> completion)
            {
                Data = data;
                Completion = completion;
            }
        }

        /// <summary>
        /// Fired for every received frame (valid or CRC-failed). Check <c>frame.Valid</c>
        /// and <c>frame.Status</c> before acting on the payload.
        /// </summary>
        public event RawMessageHandler? FrameReceived;

        /// <summary>
        /// Fired when a valid frame arrives but no typed subscriber is registered for its message ID.
        /// </summary>
        public event RawMessageHandler? UnhandledMessage;

        /// <summary>
        /// Fired when the transport reports an error, and when a message handler or the
        /// deserialization feeding it throws. Handler faults arrive wrapped in an
        /// <see cref="InvalidOperationException"/> naming the message ID, so subscribers
        /// can tell them apart from transport faults.
        /// </summary>
        public event EventHandler<Exception>? ErrorOccurred;

        /// <summary>
        /// Fired when the transport connection closes.
        /// </summary>
        public event EventHandler? ConnectionClosed;

        /// <summary>Creates an SDK client with the supplied configuration.</summary>
        public StructFrameSdk(StructFrameSdkConfig config)
        {
            _transport = config.Transport;
            _profile = config.Profile;
            _getMessageInfo = config.GetMessageInfo;
            _debug = config.Debug;
            _messageHandlers = new Dictionary<ushort, IMessageHandler[]>();

            _encoder = new FrameEncoder(_profile);
            if (config.Node != null)
            {
                SdkNodeConfig n = config.Node;
                _node = new SystemNode(_profile, config.GetMessageInfo, NodeWrite, n.SysId, n.CompId, n.WireHash,
                                       n.MaxPeers, config.BufferSize, n.Heartbeat);
                _pollIntervalMs = Math.Max(1, n.PollIntervalMs);
                _reader = _node.Reader;
            }
            else
            {
                _reader = new AccumulatingReader(_profile, config.BufferSize, config.GetMessageInfo);
            }
            _bufferSize = config.BufferSize;
            _strictOrdering = config.StrictOrdering;

            if (_transport is IBufferReceiveTransport bufferReceiveTransport)
            {
                _bufferReceiveTransport = bufferReceiveTransport;
                _onDataReceivedMemory = (_, data) => HandleIncomingData(data);
                _bufferReceiveTransport.DataReceivedMemory += _onDataReceivedMemory;
            }
            else
            {
                _onDataReceived = (_, data) => HandleIncomingData(data);
                _transport.DataReceived += _onDataReceived;
            }
            _onErrorOccurred = (_, error) => HandleError(error);
            _onConnectionClosed = (_, _) => HandleClose();

            _transport.ErrorOccurred += _onErrorOccurred;
            _transport.ConnectionClosed += _onConnectionClosed;
        }

        /// <summary>
        /// Get the profile configuration
        /// </summary>
        public ProfileConfig Profile => _profile;

        /// <summary>
        /// The <see cref="SystemNode"/> this SDK owns (<see cref="StructFrameSdkConfig.Node"/>), or null.
        /// Read its peers and set its events here; drive it through the SDK (<see cref="Poll"/>,
        /// <see cref="SendAsync{T}(T)"/>), which serializes it with the receive path. Node events run
        /// on the receive thread or the poll timer with that lock held: do not block in them.
        /// </summary>
        public SystemNode? Node => _node;

        /// <summary>Reader diagnostics (a snapshot).</summary>
        public ParserDiagnostics Diagnostics
        {
            get
            {
                lock (_nodeLock)
                {
                    return _reader.Diagnostics;
                }
            }
        }

        /// <summary>Reader diagnostics plus the node's rx/tx and peer counters, or null without a node.</summary>
        public NodeDiagnostics? NodeDiagnostics
        {
            get
            {
                if (_node == null) return null;
                lock (_nodeLock)
                {
                    return _node.Diagnostics;
                }
            }
        }

        /// <summary>
        /// Connect to the transport. When strict ordering is enabled,
        /// starts the background send queue consumer. With a node, starts the timer that
        /// polls it.
        /// </summary>
        public async Task ConnectAsync()
        {
            if (!_transport.IsConnected)
            {
                await _transport.ConnectAsync();
            }
            if (_strictOrdering) StartSendQueue();
            if (_node != null)
            {
                lock (_nodeLock)
                {
                    _pollTimer ??= new Timer(_ => PollFromTimer(), null, _pollIntervalMs, _pollIntervalMs);
                }
            }
            Log("Connected");
        }

        /// <summary>
        /// Disconnect from the transport. Stops the node's poll timer (if any) and the
        /// strict-ordering send queue (if active) before disconnecting so in-flight queued
        /// messages are cancelled cleanly.
        /// </summary>
        public async Task DisconnectAsync()
        {
            StopPollTimer();
            if (_strictOrdering) await StopSendQueueAsync();
            await _transport.DisconnectAsync();
            Log("Disconnected");
        }

        /// <summary>
        /// Run the node's timers now (the poll timer does this on its own while connected).
        /// <paramref name="nowMs"/> defaults to the SDK's monotonic millisecond clock. No-op without a node.
        /// </summary>
        public void Poll(uint? nowMs = null)
        {
            if (_node == null) return;
            lock (_nodeLock)
            {
                _node.Poll(nowMs ?? NowMs());
            }
        }

        private uint NowMs() => unchecked((uint)_clock.ElapsedMilliseconds);

        // The SDK's monotonic microsecond clock (TimeSpan ticks are 100 ns).
        private ulong NowUs() => (ulong)(_clock.Elapsed.Ticks / 10);

        /// <summary>
        /// Measure round-trip times through the SDK's node with <paramref name="count"/> Pings sent
        /// <paramref name="intervalMs"/> apart (a <see cref="LatencyProbe"/>), then wait up to
        /// <paramref name="timeoutMs"/> for the last answers. Every node answers Pings by default
        /// (<see cref="SystemNode.RespondToPing"/>). Pings unanswered after <paramref name="timeoutMs"/>
        /// count as lost. While the SDK is not connected (no poll timer) this call also polls the node.
        /// The probe replaces any Pong handler registered on the node.
        /// </summary>
        /// <param name="count">Pings to send.</param>
        /// <param name="intervalMs">Milliseconds between Pings.</param>
        /// <param name="padding">Bytes of padding in each Ping's tail (echoed in the Pong when it fits).</param>
        /// <param name="targetSys">System id of the node that should answer (0 = any).</param>
        /// <param name="targetComp">Component id of the node that should answer (0 = any).</param>
        /// <param name="timeoutMs">How long a Ping may stay unanswered.</param>
        /// <param name="ct">Cancellation token.</param>
        /// <returns>The round-trip statistics.</returns>
        /// <exception cref="InvalidOperationException">The SDK owns no node (<see cref="StructFrameSdkConfig.Node"/>).</exception>
        public async Task<LatencyReport> LatencyAsync(int count = 10, int intervalMs = 100, int padding = 0,
                                                      byte targetSys = 0, byte targetComp = 0, int timeoutMs = 1000,
                                                      CancellationToken ct = default)
        {
            SystemNode node = _node ?? throw new InvalidOperationException(
                "LatencyAsync needs an SDK that owns a node (StructFrameSdkConfig.Node)");
            LatencyProbe probe;
            lock (_nodeLock)
            {
                probe = new LatencyProbe(node, NowUs, targetSys, targetComp, padding, (ulong)Math.Max(0, timeoutMs) * 1000UL);
            }
            for (int i = 0; i < count; i++)
            {
                // The node's write is synchronous: send from the thread pool, as SendAsync does.
                await Task.Run(() =>
                {
                    lock (_nodeLock)
                    {
                        probe.Send();
                    }
                }, ct).ConfigureAwait(false);
                if (i + 1 < count) await RunNodeForAsync(intervalMs, null, ct).ConfigureAwait(false);
            }
            await RunNodeForAsync(timeoutMs, () => probe.Outstanding == 0, ct).ConfigureAwait(false);
            lock (_nodeLock)
            {
                probe.Expire();
                return probe.Report();
            }
        }

        // Wait up to ms milliseconds, or until `until` (checked with the node's lock held) is true.
        // Polls the node itself while the poll timer is not running. Returns whether `until` held.
        private async Task<bool> RunNodeForAsync(int ms, Func<bool>? until, CancellationToken ct)
        {
            var elapsed = global::System.Diagnostics.Stopwatch.StartNew();
            while (true)
            {
                lock (_nodeLock)
                {
                    if (until != null && until()) return true;
                    if (_pollTimer == null && _node != null) _node.Poll(NowMs());
                }
                long left = ms - elapsed.ElapsedMilliseconds;
                if (left <= 0) return false;
                await Task.Delay((int)Math.Min(2, left), ct).ConfigureAwait(false);
            }
        }

        private void PollFromTimer()
        {
            try
            {
                lock (_nodeLock)
                {
                    // A callback already queued when the timer stopped must not poll.
                    if (_pollTimer == null || _node == null) return;
                    _node.Poll(NowMs());
                }
            }
            catch (Exception ex)
            {
                // Keep polling; surface the fault.
                RaiseError(ex);
            }
        }

        private void StopPollTimer()
        {
            Timer? timer;
            lock (_nodeLock)
            {
                timer = _pollTimer;
                _pollTimer = null;
            }
            timer?.Dispose();
        }

        // The node's write callback (called with _nodeLock held): a synchronous send through the
        // SDK's own send path. "Would block" is any failed or short write.
        private bool NodeWrite(byte[] frame)
        {
            int written = 0;
            try
            {
                written = SendFramedBytesAsync(frame).GetAwaiter().GetResult().BytesWritten;
            }
            catch (Exception ex)
            {
                RaiseError(ex);
            }
            _lastWrite = (frame.Length, written);
            return written == frame.Length;
        }

        // Send an application message through the node: it takes the node's next sequence number
        // and identity, shared with the node's system messages. Runs on the thread pool because
        // the node's write is synchronous.
        private Task<SendResult> SendViaNodeAsync(SystemNode node, IStructFrameMessage message)
        {
            return Task.Run(() =>
            {
                SendResult result;
                lock (_nodeLock)
                {
                    _lastWrite = (0, 0);
                    bool ok = node.Send(message);
                    result = new SendResult(ok, _lastWrite.Attempted, _lastWrite.Written);
                }
                Log($"Sent message ID {message.GetMsgId()}, {result.AttemptedBytes} bytes total");
                return result;
            });
        }

        /// <summary>
        /// Subscribe to messages of a specific type.
        /// The message ID is automatically inferred from the message type.
        /// Returns an action that, when called, removes this subscription.
        /// </summary>
        public Action Subscribe<T>(MessageHandler<T> handler) where T : IStructFrameMessage<T>, new()
        {
            var temp = new T();
            ushort msgId = temp.GetMsgId();

            var typedHandler = new TypedMessageHandler<T>(handler);

            lock (_handlersLock)
            {
                _messageHandlers.TryGetValue(msgId, out var existing);
                int n = existing?.Length ?? 0;
                var updated = new IMessageHandler[n + 1];
                if (existing != null) Array.Copy(existing, updated, n);
                updated[n] = typedHandler;
                _messageHandlers[msgId] = updated;
            }
            Log($"Subscribed to message ID {msgId} ({typeof(T).Name})");

            return () =>
            {
                lock (_handlersLock)
                {
                    if (!_messageHandlers.TryGetValue(msgId, out var arr)) return;
                    int idx = Array.IndexOf(arr, typedHandler);
                    if (idx < 0) return;
                    if (arr.Length == 1)
                    {
                        _messageHandlers.Remove(msgId);
                    }
                    else
                    {
                        var updated = new IMessageHandler[arr.Length - 1];
                        Array.Copy(arr, 0, updated, 0, idx);
                        Array.Copy(arr, idx + 1, updated, idx, arr.Length - idx - 1);
                        _messageHandlers[msgId] = updated;
                    }
                }
            };
        }

        /// <summary>
        /// Send a request message and await a matching response.
        /// <para>
        /// Subscribes a one-shot handler for <typeparamref name="TResp"/> before sending
        /// <paramref name="request"/>, then waits up to <paramref name="timeoutSeconds"/>
        /// for a response that satisfies the optional <paramref name="match"/> predicate.
        /// The subscription is always removed in a finally block.
        /// </para>
        /// </summary>
        /// <typeparam name="TReq">Request message type.</typeparam>
        /// <typeparam name="TResp">Expected response message type.</typeparam>
        /// <param name="request">Message to send.</param>
        /// <param name="match">
        ///   Optional predicate applied to each received <typeparamref name="TResp"/>.
        ///   When null, the first response with the correct message ID is returned.
        /// </param>
        /// <param name="timeoutSeconds">Seconds before a <see cref="TimeoutException"/> is thrown.</param>
        /// <param name="ct">Cancellation token.</param>
        /// <returns>The first matching response.</returns>
        /// <exception cref="TimeoutException">
        ///   Thrown when no matching response arrives within <paramref name="timeoutSeconds"/> seconds.
        /// </exception>
        public async Task<TResp> RequestAsync<TReq, TResp>(
            TReq request,
            Func<TResp, bool>? match = null,
            float timeoutSeconds = 5f,
            CancellationToken ct = default)
            where TReq : IStructFrameMessage<TReq>
            where TResp : IStructFrameMessage<TResp>, new()
        {
            var tcs = new TaskCompletionSource<TResp>(TaskCreationOptions.RunContinuationsAsynchronously);

            Action? unsubscribe = Subscribe<TResp>(msg =>
            {
                if (!tcs.Task.IsCompleted && (match == null || match(msg)))
                    tcs.TrySetResult(msg);
            });

            try
            {
                await SendAsync(request).ConfigureAwait(false);
                using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
                cts.CancelAfter(TimeSpan.FromSeconds(timeoutSeconds));
                return await tcs.Task.WaitAsync(cts.Token).ConfigureAwait(false);
            }
            catch (OperationCanceledException) when (!ct.IsCancellationRequested)
            {
                var respId = new TResp().GetMsgId();
                throw new TimeoutException(
                    $"No response (msg_id={respId}) within {timeoutSeconds}s");
            }
            finally
            {
                unsubscribe?.Invoke();
            }
        }

        /// <summary>
        /// Send a framed message through the transport.
        /// <para>
        /// When <c>StrictOrdering</c> is enabled the message is placed into an internal
        /// FIFO queue; the returned Task completes when the message has been sent.
        /// When disabled, the message is sent directly and concurrently.
        /// </para>
        /// </summary>
        public async Task<SendResult> SendAsync<T>(T message, byte seq = 0, byte sysId = 0, byte compId = 0) where T : IStructFrameMessage<T>
        {
            return await SendRawAsync(message, seq, sysId, compId).ConfigureAwait(false);
        }

        /// <summary>
        /// Send a message without explicit header fields. With a node
        /// (<see cref="StructFrameSdkConfig.Node"/>) the frame takes the node's next sequence
        /// number and its SysId/CompId, shared with its heartbeats; without one it is sent with
        /// seq, sysId and compId 0, as before. Pass the header fields explicitly to bypass the node.
        /// </summary>
        public Task<SendResult> SendAsync<T>(T message) where T : IStructFrameMessage<T>
        {
            return SendRawAsync(message);
        }

        /// <summary>
        /// Send any <see cref="IStructFrameMessage"/> without explicit header fields; see
        /// <see cref="SendAsync{T}(T)"/>.
        /// </summary>
        public Task<SendResult> SendRawAsync(IStructFrameMessage message)
        {
            SystemNode? node = _node;
            if (node != null) return SendViaNodeAsync(node, message);
            return SendRawAsync(message, 0, 0, 0);
        }

        /// <summary>
        /// Send any <see cref="IStructFrameMessage"/> (including non-generic wrappers).
        /// Prefer <see cref="SendAsync{T}(T, byte, byte, byte)"/> for normal messages.
        /// </summary>
        public async Task<SendResult> SendRawAsync(IStructFrameMessage message, byte seq = 0, byte sysId = 0, byte compId = 0)
        {
            // Pooled: MaxPayload + Overhead is ~64KB for Bulk/Network profiles, which
            // would otherwise be a fresh large allocation on every send.
            byte[] buffer = ArrayPool<byte>.Shared.Rent(_profile.MaxPayload + _profile.Overhead);
            try
            {
                int bytesWritten = _encoder.Encode(buffer, 0, message, seq, sysId, compId);
                if (bytesWritten == 0)
                {
                    throw new InvalidOperationException("Failed to encode message - buffer too small or payload exceeds max size");
                }

                // The non-queued path awaits the transport's SendAsync to completion before
                // the buffer is returned to the pool; the strict-ordering queue makes its
                // own owned copy synchronously before enqueueing.
                var result = await SendFramedBytesAsync(buffer.AsMemory(0, bytesWritten)).ConfigureAwait(false);

                Log($"Sent message ID {message.GetMsgId()}, {bytesWritten} bytes total");
                return result;
            }
            finally
            {
                ArrayPool<byte>.Shared.Return(buffer);
            }
        }

        /// <summary>
        /// Send pre-serialized payload bytes as a framed message.
        /// Equivalent to Python's <c>send_raw(msg_id, data)</c> and TypeScript's <c>sendRaw(msgId, data)</c> —
        /// frames the given payload under the configured profile without requiring a message object.
        /// </summary>
        public async Task<SendResult> SendRawAsync(ushort msgId, ReadOnlyMemory<byte> payload, byte seq = 0, byte sysId = 0, byte compId = 0, byte pkgId = 0)
        {
            byte[] buffer = ArrayPool<byte>.Shared.Rent(_profile.MaxPayload + _profile.Overhead);
            try
            {
                var info = _getMessageInfo(msgId);
                int bytesWritten = _encoder.EncodeRaw(buffer, 0, msgId, payload.Span, seq, sysId, compId, pkgId, info);
                if (bytesWritten == 0)
                {
                    throw new InvalidOperationException("Failed to encode raw payload — buffer too small or payload exceeds max size");
                }
                var result = await SendFramedBytesAsync(buffer.AsMemory(0, bytesWritten)).ConfigureAwait(false);
                Log($"Sent raw message ID {msgId}, {bytesWritten} bytes total");
                return result;
            }
            finally
            {
                ArrayPool<byte>.Shared.Return(buffer);
            }
        }

        /// <summary>
        /// Re-encode a parsed frame using the current profile and send it.
        /// </summary>
        public async Task<SendResult> ReencodeAsync(FrameMsgInfo frame)
        {
            if (frame.MsgData == null)
            {
                throw new InvalidOperationException("Cannot re-encode an empty frame");
            }

            byte[] buffer = ArrayPool<byte>.Shared.Rent(_profile.MaxPayload + _profile.Overhead);
            try
            {
                var info = _getMessageInfo(frame.MsgId);
                int bytesWritten = _encoder.EncodeRaw(
                    buffer,
                    0,
                    frame.MsgId,
                    frame.GetPayloadSpan(),
                    frame.Seq,
                    frame.SysId,
                    frame.CompId,
                    frame.PkgId,
                    info);

                if (bytesWritten == 0)
                {
                    throw new InvalidOperationException("Failed to re-encode frame - buffer too small or payload exceeds max size");
                }

                var result = await SendFramedBytesAsync(buffer.AsMemory(0, bytesWritten)).ConfigureAwait(false);
                Log($"Re-encoded and sent frame ID {frame.MsgId}, {bytesWritten} bytes total");
                return result;
            }
            finally
            {
                ArrayPool<byte>.Shared.Return(buffer);
            }
        }

        /// <summary>
        /// Directly forward an already-framed message without re-encoding.
        /// Assumes the source and destination profiles are the same.
        /// </summary>
        public async Task<SendResult> ForwardAsync(FrameMsgInfo frame)
        {
            if (frame.FrameData.IsEmpty)
            {
                throw new InvalidOperationException("FrameData is required for direct forwarding");
            }

            var result = await SendFramedBytesAsync(frame.FrameData).ConfigureAwait(false);
            Log($"Forwarded frame ID {frame.MsgId}, {frame.FrameData.Length} bytes total");
            return result;
        }

        // Keep old names as thin wrappers so existing tests compile without changes.
        /// <summary>Re-encode and send a parsed frame using the configured profile.</summary>
        [Obsolete("Use ReencodeAsync")]
        public Task<SendResult> Send(FrameMsgInfo frame) => ReencodeAsync(frame);
        /// <summary>Forward an already-framed message without re-encoding.</summary>
        [Obsolete("Use ForwardAsync")]
        public Task<SendResult> SendDirect(FrameMsgInfo frame) => ForwardAsync(frame);

        /// <summary>
        /// Check if connected
        /// </summary>
        public bool IsConnected => _transport.IsConnected;

        private void HandleIncomingData(byte[] data)
            => HandleIncomingData(new ReadOnlyMemory<byte>(data));

        private void HandleIncomingData(ReadOnlyMemory<byte> data)
        {
            if (_disposed) return;
            if (_node != null)
            {
                // System messages (heartbeats, ...) are handled by the node, before any
                // application dispatch; only valid application frames come back.
                List<FrameMsgInfo> frames;
                lock (_nodeLock)
                {
                    if (MemoryMarshal.TryGetArray(data, out ArraySegment<byte> seg) && seg.Array != null)
                    {
                        frames = _node.Feed(seg.Array, seg.Offset, seg.Count, NowMs());
                    }
                    else
                    {
                        frames = _node.Feed(data.ToArray(), NowMs());
                    }
                }
                foreach (var frame in frames)
                {
                    ProcessFrame(frame);
                }
                return;
            }
            if (MemoryMarshal.TryGetArray(data, out ArraySegment<byte> segment) && segment.Array != null)
            {
                _reader.AddData(segment.Array, segment.Offset, segment.Count);
            }
            else
            {
                _reader.AddData(data.ToArray());
            }
            // TryNext keeps draining past CRC-failed and resync events and stops only when no
            // further progress is possible. Dispatch only actual frames (valid or CRC-failed)
            // to ProcessFrame, mirroring the raw-tap semantics; pure resync events are skipped.
            while (_reader.TryNext(out var frame))
            {
                if (frame.Valid || frame.Status == FrameMsgStatus.CrcFailure)
                {
                    ProcessFrame(frame);
                }
            }
        }

        private void ProcessFrame(FrameMsgInfo frame)
        {
            Log($"Received message ID {frame.MsgId}, {frame.MsgLen} bytes payload, valid={frame.Valid}");

            IMessageHandler[]? handlersCopy = null;
            lock (_handlersLock)
            {
                // COW array: safe to read the reference under the lock and iterate outside it
                // without copying — Subscribe/Unsubscribe never mutate an array in place.
                if (_messageHandlers.TryGetValue(frame.MsgId, out var handlers) && handlers.Length > 0)
                    handlersCopy = handlers;
            }

            // Nobody is listening for this frame: skip the per-frame clone entirely.
            bool hasTap = FrameReceived != null;
            bool hasTyped = frame.Valid && handlersCopy != null;
            bool hasUnhandled = frame.Valid && handlersCopy == null && UnhandledMessage != null;
            if (!hasTap && !hasTyped && !hasUnhandled)
            {
                return;
            }

            // Clone frame bytes before dispatch so callback consumers never observe
            // transport buffer reuse from subsequent reads.
            FrameMsgInfo dispatchFrame = CloneFrameForDispatch(frame);

            // FrameReceived fires for all frames (raw tap) — valid and CRC-failed alike.
            FrameReceived?.Invoke(dispatchFrame);

            if (!dispatchFrame.Valid)
            {
                // Do not dispatch invalid (e.g. CRC-failed) frames to typed subscribers.
                return;
            }

            if (handlersCopy != null)
            {
                foreach (var handler in handlersCopy)
                {
                    try
                    {
                        handler.Invoke(dispatchFrame);
                    }
                    catch (Exception ex)
                    {
                        // Keep dispatching to the remaining subscribers — one faulty
                        // handler must not silence the others — but surface the failure
                        // instead of dropping it into debug-only logging.
                        Log($"Handler error for message ID {dispatchFrame.MsgId}: {ex.Message}");
                        RaiseError(new InvalidOperationException(
                            $"Handler for message ID {dispatchFrame.MsgId} threw {ex.GetType().Name}: {ex.Message}", ex));
                    }
                }
            }
            else
            {
                UnhandledMessage?.Invoke(dispatchFrame);
            }
        }

        private static FrameMsgInfo CloneFrameForDispatch(FrameMsgInfo frame)
        {
            if (frame.FrameData.IsEmpty)
            {
                return frame;
            }

            byte[] ownedFrame = frame.FrameData.ToArray();
            var cloned = frame;
            cloned.FrameData = ownedFrame;

            // The payload can be re-derived from the frame copy only when MsgData is the very
            // buffer FrameData slices (as the readers produce it). Otherwise (for example a
            // frame whose payload was already copied out) copy the payload on its own.
            if (MemoryMarshal.TryGetArray(frame.FrameData, out ArraySegment<byte> frameSegment) &&
                ReferenceEquals(frameSegment.Array, frame.MsgData))
            {
                int payloadOffset = frame.MsgDataOffset - frameSegment.Offset;
                if (payloadOffset >= 0 && payloadOffset + frame.MsgLen <= ownedFrame.Length)
                {
                    cloned.MsgData = ownedFrame;
                    cloned.MsgDataOffset = payloadOffset;
                    return cloned;
                }
            }

            cloned.MsgData = frame.GetPayloadSpan().ToArray();
            cloned.MsgDataOffset = 0;
            return cloned;
        }

        private async Task<SendResult> SendFramedBytesAsync(ReadOnlyMemory<byte> framedData)
        {
            if (_strictOrdering)
            {
                Channel<QueuedMessage>? queue;
                lock (_handlersLock)
                {
                    queue = _sendQueue;
                }
                if (queue == null)
                {
                    throw new InvalidOperationException("Send queue is not running — call ConnectAsync first");
                }

                var tcs = new TaskCompletionSource<SendResult>(TaskCreationOptions.RunContinuationsAsynchronously);
                byte[] bytes = framedData.ToArray();
                if (!queue.Writer.TryWrite(new QueuedMessage(bytes, tcs)))
                {
                    throw new InvalidOperationException("Send queue is closed — transport may be disconnected");
                }

                return await tcs.Task.ConfigureAwait(false);
            }
            else
            {
                int attempted = framedData.Length;
                int bytesWritten = await _transport.SendAsync(framedData).ConfigureAwait(false);
                return new SendResult(bytesWritten == attempted, attempted, bytesWritten);
            }
        }

        private void HandleError(Exception error)
        {
            Log($"Transport error: {error.Message}");
            RaiseError(error);
        }

        /// <summary>
        /// Publish an error to <see cref="ErrorOccurred"/> without the transport-specific
        /// log line. A subscriber that itself throws must not break the caller's loop.
        /// </summary>
        private void RaiseError(Exception error)
        {
            var handler = ErrorOccurred;
            if (handler == null) return;
            try
            {
                handler.Invoke(this, error);
            }
            catch (Exception ex)
            {
                Log($"ErrorOccurred subscriber threw: {ex.Message}");
            }
        }

        private void HandleClose()
        {
            Log("Transport closed");
            ConnectionClosed?.Invoke(this, EventArgs.Empty);
            if (_strictOrdering) _ = StopSendQueueAsync();
            lock (_nodeLock)
            {
                _reader.Reset();
            }
        }

        private void StartSendQueue()
        {
            var queue = Channel.CreateUnbounded<QueuedMessage>(new UnboundedChannelOptions
            {
                SingleReader = true
            });
            var cts = new CancellationTokenSource();
            lock (_handlersLock)
            {
                _sendQueue = queue;
                _sendQueueCts = cts;
                _sendQueueTask = SendQueueConsumerAsync(queue, cts.Token);
            }
        }

        private Task StopSendQueueAsync()
        {
            Channel<QueuedMessage>? queue;
            CancellationTokenSource? cts;
            Task? consumerTask;

            lock (_handlersLock)
            {
                queue = _sendQueue;
                cts = _sendQueueCts;
                consumerTask = _sendQueueTask;
                _sendQueue = null;
                _sendQueueCts = null;
                _sendQueueTask = null;
            }

            if (queue != null)
            {
                queue.Writer.TryComplete();
                // Drain remaining queued messages and cancel them.
                while (queue.Reader.TryRead(out var queued))
                {
                    queued.Completion.TrySetCanceled();
                }
            }

            cts?.Cancel();
            cts?.Dispose();

            // Do NOT await consumerTask: the consumer may be blocked inside an
            // in-flight transport.SendAsync that has no cancellation support.
            // We've completed the channel and cancelled the token, so the consumer
            // will exit on its own after the current send finishes or throws.
            _ = consumerTask; // suppress unused-variable warning
            return Task.CompletedTask;
        }

        private async Task SendQueueConsumerAsync(Channel<QueuedMessage> queue, CancellationToken ct)
        {
            try
            {
                await foreach (var queued in queue.Reader.ReadAllAsync(ct).ConfigureAwait(false))
                {
                    try
                    {
                        int attempted = queued.Data.Length;
                        int bytesWritten = await _transport.SendAsync(queued.Data).ConfigureAwait(false);
                        queued.Completion.TrySetResult(new SendResult(bytesWritten == attempted, attempted, bytesWritten));
                    }
                    catch (Exception ex)
                    {
                        queued.Completion.TrySetException(ex);
                        Log($"Send queue error: {ex.Message}");
                    }
                }
            }
            catch (OperationCanceledException)
            {
                // Expected on disconnect/dispose.
            }
        }

        private void Log(string message)
        {
            if (_debug)
            {
                Console.WriteLine($"[StructFrameSdk] {message}");
            }
        }

        private bool _disposed;

        /// <summary>
        /// Releases resources used by the SDK.
        /// Call <see cref="DisconnectAsync"/> before Dispose to drain the send queue cleanly.
        /// </summary>
        public void Dispose()
        {
            Dispose(true);
            GC.SuppressFinalize(this);
        }

        /// <summary>
        /// Releases the unmanaged resources and optionally releases the managed resources.
        /// </summary>
        protected virtual void Dispose(bool disposing)
        {
            if (!_disposed)
            {
                if (disposing)
                {
                    // Unsubscribe transport events first to prevent callbacks into a disposed SDK.
                    if (_bufferReceiveTransport != null && _onDataReceivedMemory != null)
                    {
                        _bufferReceiveTransport.DataReceivedMemory -= _onDataReceivedMemory;
                    }
                    if (_onDataReceived != null)
                    {
                        _transport.DataReceived -= _onDataReceived;
                    }
                    _transport.ErrorOccurred -= _onErrorOccurred;
                    _transport.ConnectionClosed -= _onConnectionClosed;
                    StopPollTimer();

                    if (_strictOrdering)
                    {
                        // Best-effort synchronous teardown of the send queue.
                        Channel<QueuedMessage>? queue;
                        CancellationTokenSource? cts;
                        lock (_handlersLock)
                        {
                            queue = _sendQueue;
                            cts = _sendQueueCts;
                            _sendQueue = null;
                            _sendQueueCts = null;
                            _sendQueueTask = null;
                        }
                        queue?.Writer.TryComplete();
                        while (queue?.Reader.TryRead(out var queued) == true)
                            queued.Completion.TrySetCanceled();
                        cts?.Cancel();
                        cts?.Dispose();
                    }
                }
                _disposed = true;
            }
        }
    }
}
