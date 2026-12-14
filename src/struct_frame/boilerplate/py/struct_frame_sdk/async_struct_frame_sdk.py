"""Async Struct Frame SDK Client
High-level interface for sending and receiving framed messages using asyncio.

Like the synchronous SDK, this drives the profile-based ``AccumulatingReader``
directly (mirroring the TypeScript SDK). Frame parsing is synchronous and cheap;
only the transport I/O (connect/disconnect/send) is awaited. The reader owns a
bounded internal buffer and resyncs past corrupt or partial frames on its own.

With ``node`` set, the SDK owns a ``SystemNode`` as the synchronous SDK does; an asyncio
task drives its timers and sends the frames it produces.
"""

import asyncio
from typing import Callable, Dict, List, Optional, Any
from dataclasses import dataclass

from .async_transport import IAsyncTransport
from .transport import SendResult
from .struct_frame_sdk import SdkNodeConfig, monotonic_ms

# frame_profiles lives in the parent package; fall back to a top-level module when the SDK
# is used on its own as a top-level package.
try:
    from ..frame_profiles import ProfileConfig, MessageInfo, AccumulatingReader, encode_message, _msg_id_of
    from ..system_node import SystemNode
    from ..link_session import AsyncLinkSession
except ImportError:  # pragma: no cover - SDK used as a top-level package
    from frame_profiles import ProfileConfig, MessageInfo, AccumulatingReader, encode_message, _msg_id_of
    from system_node import SystemNode
    from link_session import AsyncLinkSession


GetMessageInfo = Callable[[int], Optional[MessageInfo]]
MessageHandler = Callable[[Any, int], None]


class MessageCodec:
    """Message codec interface - deserializes raw bytes into message objects."""

    msg_id: int

    def deserialize(self, data: bytes) -> Any:
        raise NotImplementedError


@dataclass
class AsyncStructFrameSdkConfig:
    """Async Struct Frame SDK Configuration.

    Attributes:
        transport: Async transport layer (IAsyncTransport).
        profile: Frame profile configuration (e.g. PROFILE_STANDARD_CONFIG).
        get_message_info: Callback for looking up message metadata by ID. Required
            for minimal profiles; recommended for CRC profiles.
        buffer_size: Size of the reader's internal accumulation buffer.
        debug: Enable debug logging.
        on_error: Called with any transport error, handler exception, or
            deserialization failure. Without it these are only visible when
            ``debug`` is on, so production code cannot tell that a message was
            dropped. The callback must not raise.
        node: Own a SystemNode with these settings (heartbeat, peers, shared sequence).
    """
    transport: IAsyncTransport
    profile: ProfileConfig
    get_message_info: Optional[GetMessageInfo] = None
    buffer_size: int = 4096
    debug: bool = False
    on_error: Optional[Callable[[Exception], None]] = None
    node: Optional[SdkNodeConfig] = None


class AsyncStructFrameSdk:
    """Main SDK Client for async operations."""

    def __init__(self, config: AsyncStructFrameSdkConfig):
        self.transport = config.transport
        self.profile = config.profile
        self.get_message_info = config.get_message_info
        self.debug = config.debug
        self._on_error = config.on_error
        self.message_handlers: Dict[int, List[MessageHandler]] = {}
        self.message_codecs: Dict[int, MessageCodec] = {}
        self._node_config = config.node
        self._poll_task: Optional[asyncio.Task] = None
        self._outbox: List[bytes] = []
        self.node: Optional[SystemNode] = None
        if config.node is not None:
            n = config.node
            # Writes cannot block inside the node; its frames are queued and the poll task
            # sends them.
            self.node = SystemNode(config.profile, config.get_message_info, self._queue_frame,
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

        # Transport callbacks are synchronous; parsing is synchronous and cheap.
        self.transport.set_data_callback(self._handle_incoming_data)
        self.transport.set_error_callback(self._handle_error)
        self.transport.set_close_callback(self._handle_close)

    async def connect(self) -> None:
        """Connect to the transport (and start the node's poll task, if any)."""
        await self.transport.connect()
        self._log('Connected')
        if self.node is not None and self._poll_task is None:
            self._poll_task = asyncio.get_running_loop().create_task(self._poll_loop())

    async def disconnect(self) -> None:
        """Disconnect from the transport (and stop the node's poll task)."""
        task, self._poll_task = self._poll_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self.transport.disconnect()
        self._log('Disconnected')

    async def poll(self, now_ms: Optional[int] = None) -> None:
        """Run the node's timers now and send what they produced (the poll task does this)."""
        if self.node is None:
            return
        self.node.poll(monotonic_ms() if now_ms is None else now_ms)
        await self._flush()

    async def _poll_loop(self) -> None:
        assert self._node_config is not None  # only started for an SDK with a node
        while True:
            await asyncio.sleep(self._node_config.poll_interval)
            try:
                await self.poll()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # keep polling; surface the fault
                self._raise_error(e)

    def _queue_frame(self, frame: bytes) -> bool:
        self._outbox.append(frame)
        return True

    async def _flush(self) -> None:
        while self._outbox:
            frame = self._outbox.pop(0)
            try:
                await self.transport.send(frame)
            except Exception as e:
                self._raise_error(e)

    async def latency(self, count: int = 10, interval_ms: int = 100, padding: int = 0,
                      target=(0, 0), timeout_ms: int = 1000):
        """Measure round-trip times with ``count`` Pings (a LatencyReport)."""
        if self.node is None:
            raise RuntimeError("latency needs an SDK that owns a node (config.node)")

        async def pump(seconds: float) -> None:
            await self._flush()
            await asyncio.sleep(seconds)

        session = AsyncLinkSession(self.node, pump, poll=self._poll_task is None)
        return await session.latency(count, interval_ms, padding, target, timeout_ms)

    @property
    def diagnostics(self):
        """Reader diagnostics (plus rx/tx and peer counters when the SDK owns a node)."""
        return self.node.diagnostics if self.node is not None else self.reader.diagnostics

    async def __aenter__(self) -> 'AsyncStructFrameSdk':
        """Async context manager entry: connect and return self."""
        await self.connect()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit: always disconnect."""
        await self.disconnect()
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

    async def send_raw(self, msg_id: int, data: bytes,
                       seq: int = 0, sys_id: int = 0, comp_id: int = 0) -> SendResult:
        """Frame a pre-serialized payload with the configured profile and send it."""
        info = self.get_message_info(msg_id) if self.get_message_info else None
        magic1 = info.magic1 if info is not None else 0
        magic2 = info.magic2 if info is not None else 0
        # Avoid copying when already an immutable bytes object.
        payload = data if type(data) is bytes else bytes(data)

        raw_cls = type('_RawMessage', (), {
            'MSG_ID': msg_id,
            'MAGIC1': magic1,
            'MAGIC2': magic2,
            'serialize': lambda self_: payload,
        })
        framed = encode_message(self.profile, raw_cls(), seq=seq, sys_id=sys_id, comp_id=comp_id)
        attempted = len(framed)
        written = await self.transport.send(framed)
        self._log(f'Sent message ID {msg_id}, {len(payload)} payload bytes')
        return SendResult(success=written == attempted, attempted_bytes=attempted, bytes_written=written)

    async def send(self, message: Any, seq: Optional[int] = None, sys_id: Optional[int] = None,
                   comp_id: Optional[int] = None) -> SendResult:
        """Send a generated message object (exposes MSG_ID/msg_id and serialize()).

        With a node and no explicit header fields, the frame takes the node's next sequence
        number and identity, shared with its system messages.
        """
        if self.node is not None and seq is None and sys_id is None and comp_id is None:
            framed = self.node.encode(message)
            attempted = len(framed)
            written = await self.transport.send(framed)
            if written == attempted:
                self.node.mark_sent(framed)
            self._log(f'Sent message ID {_msg_id_of(message)}, {attempted} frame bytes')
            return SendResult(success=written == attempted, attempted_bytes=attempted, bytes_written=written)
        framed = encode_message(self.profile, message, seq=seq or 0, sys_id=sys_id or 0,
                                comp_id=comp_id or 0)
        attempted = len(framed)
        written = await self.transport.send(framed)
        msg_id = _msg_id_of(message)
        self._log(f'Sent message ID {msg_id}, {attempted} frame bytes')
        return SendResult(success=written == attempted, attempted_bytes=attempted, bytes_written=written)

    async def request(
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
        """Send request_msg and await a matching response.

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
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()

        def _handler(message: Any, _msg_id: int) -> None:
            if not future.done() and (match is None or match(message)):
                loop.call_soon_threadsafe(future.set_result, message)

        unsubscribe = self.subscribe(response_msg_id, _handler)
        try:
            await self.send(request_msg, seq=seq, sys_id=sys_id, comp_id=comp_id)
            try:
                return await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
            except asyncio.TimeoutError:
                raise TimeoutError(
                    f'No response (msg_id={response_msg_id}) within {timeout}s'
                )
        finally:
            unsubscribe()

    def is_connected(self) -> bool:
        """Check if connected"""
        return self.transport.is_connected()

    def _handle_incoming_data(self, data: bytes) -> None:
        """Feed incoming bytes to the reader and dispatch every complete frame."""
        if self.node is not None:
            for result in self.node.feed(data, monotonic_ms()):
                self._dispatch(result)
            return
        self.reader.add_data(data)
        while True:
            result = self.reader.try_next()
            if result is None:
                break
            if not result.valid:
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
            print(f'[AsyncStructFrameSdk] {message}')
