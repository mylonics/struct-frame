"""Struct Frame SDK Client
High-level interface for sending and receiving framed messages.

The SDK drives the profile-based ``AccumulatingReader`` directly (mirroring the
TypeScript SDK). The reader owns a bounded internal buffer and resyncs past
corrupt or partial frames on its own, so the SDK no longer needs an external
``parse()``/``frame()`` adapter and cannot stall or grow its buffer without
limit on a noisy link.

With ``node`` set, the SDK owns a ``SystemNode``: received bytes go through it (system
messages such as heartbeats are handled there, before any application dispatch), a background
thread drives its timers, and ``send`` numbers frames from the node's sequence counter.
"""

import threading
import time
from typing import Callable, Dict, List, Optional, Any
from dataclasses import dataclass, field

from .transport import ITransport, SendResult

# frame_profiles lives in the parent package (the generated output package). When the SDK
# is used on its own as a top-level package, fall back to a top-level frame_profiles.
try:
    from ..frame_profiles import ProfileConfig, MessageInfo, AccumulatingReader, encode_message, _msg_id_of
    from ..system_node import HeartbeatConfig, SystemNode
    from ..link_session import LinkSession
except ImportError:  # pragma: no cover - SDK used as a top-level package
    from frame_profiles import ProfileConfig, MessageInfo, AccumulatingReader, encode_message, _msg_id_of
    from system_node import HeartbeatConfig, SystemNode
    from link_session import LinkSession


# Callback that returns message metadata (size, magic numbers) for a message ID.
GetMessageInfo = Callable[[int], Optional[MessageInfo]]

# Message handler: (message_or_raw_payload, msg_id) -> None
MessageHandler = Callable[[Any, int], None]


class MessageCodec:
    """Message codec interface - deserializes raw bytes into message objects.

    Implementations expose a ``msg_id`` attribute and a ``deserialize(bytes)``
    method. Used to turn raw payload bytes into typed message objects before
    handlers are invoked.
    """

    msg_id: int

    def deserialize(self, data: bytes) -> Any:
        raise NotImplementedError


@dataclass
class SdkNodeConfig:
    """The SystemNode an SDK owns (see the Heartbeat and Nodes docs page).

    Attributes:
        sys_id, comp_id: This node's identity (written into frames on profiles that carry it).
        wire_hash: Your schema's ``WIRE_HASH``, reported in heartbeats (0 = unknown).
        heartbeat: Heartbeat settings; sending is off unless ``heartbeat.enabled``.
        max_peers: Size of the peer table.
        poll_interval: Seconds between the background thread's ``poll`` calls.
    """
    sys_id: int = 0
    comp_id: int = 0
    wire_hash: int = 0
    heartbeat: HeartbeatConfig = field(default_factory=HeartbeatConfig)
    max_peers: int = 16
    poll_interval: float = 0.01


def monotonic_ms() -> int:
    """A u32 millisecond clock for SystemNode."""
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


@dataclass
class StructFrameSdkConfig:
    """Struct Frame SDK Configuration.

    Attributes:
        transport: Transport layer (sync ITransport).
        profile: Frame profile configuration (e.g. PROFILE_STANDARD_CONFIG).
        get_message_info: Callback for looking up message metadata by ID. Required
            for minimal profiles (no length field); optional but recommended for
            CRC profiles so extension-aware CRC validation has the magic numbers.
        buffer_size: Size of the reader's internal accumulation buffer. Must be at
            least as large as the biggest framed message expected on this profile.
        debug: Enable debug logging.
        on_error: Called with any transport error, handler exception, or
            deserialization failure. Without it these are only visible when
            ``debug`` is on, so production code cannot tell that a message was
            dropped. The callback must not raise.
        node: Own a SystemNode with these settings (heartbeat, peers, shared sequence).
    """
    transport: ITransport
    profile: ProfileConfig
    get_message_info: Optional[GetMessageInfo] = None
    buffer_size: int = 4096
    debug: bool = False
    on_error: Optional[Callable[[Exception], None]] = None
    node: Optional[SdkNodeConfig] = None


class StructFrameSdk:
    """Main SDK Client for synchronous operations."""

    def __init__(self, config: StructFrameSdkConfig):
        self.transport = config.transport
        self.profile = config.profile
        self.get_message_info = config.get_message_info
        self.debug = config.debug
        self._on_error = config.on_error
        self.message_handlers: Dict[int, List[MessageHandler]] = {}
        self.message_codecs: Dict[int, MessageCodec] = {}
        self._lock = threading.RLock()
        self._last_write = (0, 0)
        self._poll_thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._node_config = config.node
        self.node: Optional[SystemNode] = None
        if config.node is not None:
            n = config.node
            self.node = SystemNode(config.profile, config.get_message_info, self._node_write,
                                   sys_id=n.sys_id, comp_id=n.comp_id, wire_hash=n.wire_hash,
                                   max_peers=n.max_peers, buffer_size=config.buffer_size,
                                   heartbeat=n.heartbeat)
            self.reader = self.node._reader
        else:
            self.reader = AccumulatingReader(
                config.profile,
                get_message_info=config.get_message_info,
                buffer_size=config.buffer_size,
            )

        # Set up transport callbacks
        self.transport.set_data_callback(self._handle_incoming_data)
        self.transport.set_error_callback(self._handle_error)
        self.transport.set_close_callback(self._handle_close)

    def connect(self) -> None:
        """Connect to the transport (and start the node's poll thread, if any)."""
        self.transport.connect()
        self._log('Connected')
        if self.node is not None and self._poll_thread is None:
            self._stop.clear()
            self._poll_thread = threading.Thread(target=self._poll_loop, name='struct-frame-node',
                                                 daemon=True)
            self._poll_thread.start()

    def disconnect(self) -> None:
        """Disconnect from the transport (and stop the node's poll thread)."""
        self._stop.set()
        thread, self._poll_thread = self._poll_thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        self.transport.disconnect()
        self._log('Disconnected')

    def poll(self, now_ms: Optional[int] = None) -> None:
        """Run the node's timers now (the poll thread does this on its own)."""
        if self.node is not None:
            with self._lock:
                self.node.poll(monotonic_ms() if now_ms is None else now_ms)

    def _poll_loop(self) -> None:
        assert self._node_config is not None  # only started for an SDK with a node
        while not self._stop.wait(self._node_config.poll_interval):
            try:
                self.poll()
            except Exception as e:  # keep polling; surface the fault
                self._raise_error(e)

    def _node_write(self, frame: bytes) -> bool:
        try:
            written = self.transport.send(frame)
        except Exception as e:
            self._raise_error(e)
            written = 0
        self._last_write = (len(frame), written)
        return written == len(frame)

    def link_session(self) -> LinkSession:
        """A LinkSession on the SDK's node (the SDK's threads do the I/O and polling)."""
        if self.node is None:
            raise RuntimeError("latency and link tests need an SDK that owns a node (config.node)")
        return LinkSession(self.node, time.sleep, lock=self._lock, poll=self._poll_thread is None)

    def latency(self, count: int = 10, interval_ms: int = 100, padding: int = 0, target=(0, 0),
                timeout_ms: int = 1000):
        """Measure round-trip times with ``count`` Pings (a LatencyReport)."""
        return self.link_session().latency(count, interval_ms, padding, target, timeout_ms)

    @property
    def diagnostics(self):
        """Reader diagnostics (plus rx/tx and peer counters when the SDK owns a node)."""
        with self._lock:
            return self.node.diagnostics if self.node is not None else self.reader.diagnostics

    def __enter__(self) -> 'StructFrameSdk':
        """Context manager entry: connect and return self."""
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit: always disconnect."""
        self.disconnect()
        return False

    def register_codec(self, codec: MessageCodec) -> None:
        """Register a message codec for automatic deserialization"""
        self.message_codecs[codec.msg_id] = codec

    def subscribe(self, msg_id: int, handler: MessageHandler) -> Callable[[], None]:
        """Subscribe to messages with a specific message ID.

        Returns an unsubscribe function.
        """
        if msg_id not in self.message_handlers:
            self.message_handlers[msg_id] = []
        self.message_handlers[msg_id].append(handler)
        self._log(f'Subscribed to message ID {msg_id}')

        def unsubscribe():
            handlers = self.message_handlers.get(msg_id)
            if handlers and handler in handlers:
                handlers.remove(handler)

        return unsubscribe

    def send_raw(self, msg_id: int, data: bytes,
                 seq: int = 0, sys_id: int = 0, comp_id: int = 0) -> SendResult:
        """Frame a pre-serialized payload with the configured profile and send it."""
        info = self.get_message_info(msg_id) if self.get_message_info else None
        magic1 = info.magic1 if info is not None else 0
        magic2 = info.magic2 if info is not None else 0
        # Avoid copying when already an immutable bytes object.
        payload = data if type(data) is bytes else bytes(data)

        # encode_message reads MSG_ID and MAGIC1/MAGIC2 from the message's class,
        # so expose them as class attributes on a lightweight raw wrapper.
        raw_cls = type('_RawMessage', (), {
            'MSG_ID': msg_id,
            'MAGIC1': magic1,
            'MAGIC2': magic2,
            'serialize': lambda self_: payload,
        })
        framed = encode_message(self.profile, raw_cls(), seq=seq, sys_id=sys_id, comp_id=comp_id)
        attempted = len(framed)
        written = self.transport.send(framed)
        self._log(f'Sent message ID {msg_id}, {len(payload)} payload bytes')
        return SendResult(success=written == attempted, attempted_bytes=attempted, bytes_written=written)

    def send(self, message: Any, seq: Optional[int] = None, sys_id: Optional[int] = None,
             comp_id: Optional[int] = None) -> SendResult:
        """Send a generated message object (exposes MSG_ID/msg_id and serialize()).

        With a node and no explicit header fields, the frame takes the node's next sequence
        number and identity, shared with its system messages. Explicit ``seq``/``sys_id``/
        ``comp_id`` are written as given (0 when omitted without a node).
        """
        if self.node is not None and seq is None and sys_id is None and comp_id is None:
            with self._lock:
                self._last_write = (0, 0)
                ok = self.node.send(message)
                attempted, written = self._last_write
            self._log(f'Sent message ID {_msg_id_of(message)}, {attempted} frame bytes')
            return SendResult(success=ok, attempted_bytes=attempted, bytes_written=written)
        framed = encode_message(self.profile, message, seq=seq or 0, sys_id=sys_id or 0,
                                comp_id=comp_id or 0)
        attempted = len(framed)
        written = self.transport.send(framed)
        msg_id = _msg_id_of(message)
        self._log(f'Sent message ID {msg_id}, {attempted} frame bytes')
        return SendResult(success=written == attempted, attempted_bytes=attempted, bytes_written=written)

    def request(
        self,
        request_msg: Any,
        response_msg_class: type,
        *,
        match: Optional[Callable[[Any], bool]] = None,
        timeout: float = 5.0,
        seq: int = 0,
        sys_id: int = 0,
        comp_id: int = 0,
    ) -> Any:
        """Send request_msg and block until a matching response arrives.

        Subscribes a one-shot handler for response_msg_class.msg_id, sends the
        request, then waits up to *timeout* seconds for a response that satisfies
        the optional *match* predicate.  The subscription is always cleaned up.

        Args:
            request_msg:        Message to send (must expose MSG_ID/msg_id).
            response_msg_class: Expected response type; its msg_id determines what
                                to listen for.
            match:              Optional predicate called on each deserialized
                                response.  If None, the first response with the
                                correct msg_id is returned.
            timeout:            Seconds to wait before raising TimeoutError.

        Returns:
            Deserialized response object (or raw bytes if no codec is registered).

        Raises:
            TimeoutError: No matching response arrived within *timeout* seconds.
        """
        response_msg_id = _msg_id_of(response_msg_class)
        if response_msg_id is None:
            raise ValueError(
                f'{response_msg_class!r} has no MSG_ID or msg_id attribute; '
                'cannot determine response message ID'
            )
        event = threading.Event()
        result_holder: List[Any] = []

        def _handler(message: Any, _msg_id: int) -> None:
            if match is None or match(message):
                result_holder.append(message)
                event.set()

        unsubscribe = self.subscribe(response_msg_id, _handler)
        try:
            self.send(request_msg, seq=seq, sys_id=sys_id, comp_id=comp_id)
            if not event.wait(timeout=timeout):
                raise TimeoutError(
                    f'No response (msg_id={response_msg_id}) within {timeout}s'
                )
            return result_holder[0]
        finally:
            unsubscribe()

    def request_raw(
        self,
        request_msg: Any,
        response_msg_id: int,
        *,
        match: Optional[Callable[[bytes], bool]] = None,
        timeout: float = 5.0,
    ) -> bytes:
        """Generic variant of request(): returns raw payload bytes.

        No response class or codec needed — just the expected response msg_id.
        Useful for proxies, bridges, and tests that don't import generated types.

        Raises:
            TimeoutError: No matching response arrived within *timeout* seconds.
        """
        event = threading.Event()
        result_holder: List[bytes] = []

        def _handler(payload: Any, _msg_id: int) -> None:
            if hasattr(payload, 'serialize'):
                raw: bytes = bytes(payload.serialize())
            elif isinstance(payload, (bytes, bytearray)):
                raw = bytes(payload)
            else:
                raw = bytes(payload)
            if match is None or match(raw):
                result_holder.append(raw)
                event.set()

        unsubscribe = self.subscribe(response_msg_id, _handler)
        try:
            self.send(request_msg)
            if not event.wait(timeout=timeout):
                raise TimeoutError(
                    f'No response (msg_id={response_msg_id}) within {timeout}s'
                )
            return result_holder[0]
        finally:
            unsubscribe()

    def is_connected(self) -> bool:
        """Check if connected"""
        return self.transport.is_connected()

    def _handle_incoming_data(self, data: bytes) -> None:
        """Feed incoming bytes to the reader and dispatch every complete frame."""
        if self.node is not None:
            with self._lock:
                frames = self.node.feed(data, monotonic_ms())
            for result in frames:
                self._dispatch(result)
            return
        self.reader.add_data(data)
        while True:
            result = self.reader.try_next()
            if result is None:
                # No more progress possible; trailing partial (if any) remains buffered.
                break
            if not result.valid:
                # Surfaced CRC failure / resync skip — keep draining.
                continue
            self._dispatch(result)

    def _dispatch(self, result) -> None:
        """Deserialize (if a codec is registered) and notify handlers."""
        self._log(f'Received message ID {result.msg_id}, {result.msg_len} bytes')
        handlers = self.message_handlers.get(result.msg_id)
        if not handlers:
            return

        message: Any = result.msg_data
        codec = self.message_codecs.get(result.msg_id)
        if codec:
            try:
                message = codec.deserialize(result.msg_data)
            except Exception as e:
                # Do not fall through with the raw payload: handlers registered
                # through a codec expect the decoded type, and handing them bytes
                # only turns one silent failure into two.
                self._log(f'Failed to deserialize message ID {result.msg_id}: {e}')
                self._raise_error(e)
                return

        for handler in list(handlers):
            try:
                handler(message, result.msg_id)
            except Exception as e:
                # Keep dispatching to the remaining handlers, but surface the fault.
                self._log(f'Handler error for message ID {result.msg_id}: {e}')
                self._raise_error(e)

    def _handle_error(self, error: Exception) -> None:
        """Handle transport error"""
        self._log(f'Transport error: {error}')
        self._raise_error(error)

    def _raise_error(self, error: Exception) -> None:
        """Publish an error to the configured on_error callback, if any."""
        if self._on_error is None:
            return
        try:
            self._on_error(error)
        except Exception as e:
            self._log(f'on_error callback raised: {e}')

    def _handle_close(self) -> None:
        """Handle transport close - discard any partial frame state."""
        self._log('Transport closed')
        self.reader.reset()

    def _log(self, message: str) -> None:
        """Log debug message"""
        if self.debug:
            print(f'[StructFrameSdk] {message}')
