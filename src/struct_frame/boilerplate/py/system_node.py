"""SystemNode: one endpoint of a struct-frame link, with the heartbeat service.

The node is sans-IO. It owns a frame reader (system messages delivered), the transmit sequence
counter and the node's ``(sys_id, comp_id)``; the application gives it received bytes
(``feed``), drives its timers (``poll``) and supplies a ``write(bytes) -> bool`` callback that
returns False when the link would block. The node never reads a clock: every call takes the
time as an int in milliseconds, and all time and counter arithmetic is wrap-safe u32
(``u32_diff``), so a 32-bit tick counter works.

Application frames pass through ``feed``; system messages go to the node's services. The
heartbeat service sends ``Heartbeat`` (and optionally ``LinkStats``) every ``interval_ms`` once
enabled, and tracks the heartbeats of the peers it hears whether or not it sends its own.
The behaviour is specified in conformance section 9.5; every runtime implements it
identically and ``tests/test_node_cross_lang.py`` compares them.
"""

from typing import Callable, Dict, List, Optional

try:
    from .frame_profiles import AccumulatingReader, MessageInfo, ProfileConfig, encode_message
    from . import sf_system, system_frames
except ImportError:  # pragma: no cover - flat layout (tests import the runtime directly)
    from frame_profiles import AccumulatingReader, MessageInfo, ProfileConfig, encode_message
    import sf_system
    import system_frames

U32 = 0xFFFFFFFF
U64 = 0xFFFFFFFFFFFFFFFF


def u32_diff(a: int, b: int) -> int:
    """Signed ``a - b`` of two u32 values (times or counters that may have wrapped)."""
    d = (a - b) & U32
    return d - (1 << 32) if d & 0x80000000 else d


def combine_wire_hashes(packages) -> int:
    """The wire hash of several packages together, for a node whose schema spans them.

    FNV-1a-32 over each package's ``WIRE_HASH`` as a little-endian u32, in order of package
    id and then name (a package without an id counts as 0); one package's combined hash is
    its own. ``packages`` holds ``(package_id, name, wire_hash)`` tuples. The generated
    package's ``WIRE_HASH`` is this value over every package generated with it.
    """
    packages = list(packages)
    if len(packages) == 1:
        return packages[0][2] & U32
    h = 0x811C9DC5
    for _pkg_id, _name, wire_hash in sorted(packages, key=lambda p: (p[0] or 0, p[1])):
        for byte in (wire_hash & U32).to_bytes(4, "little"):
            h = ((h ^ byte) * 0x01000193) & U32
    return h


class Peer:
    """What the node knows about a node it hears heartbeats from."""

    __slots__ = ("sys_id", "comp_id", "up", "last_ms", "counter", "uptime_ms", "interval_ms",
                 "state", "wire_hash", "node_type", "flags", "protocol_version", "lost",
                 "last_link_stats")

    def __init__(self, sys_id: int, comp_id: int):
        self.sys_id = sys_id
        self.comp_id = comp_id
        self.up = False
        self.last_ms = 0
        self.counter = 0
        self.uptime_ms = 0
        self.interval_ms = 0
        self.state = 0
        self.wire_hash = 0
        self.node_type = 0
        self.flags = 0
        self.protocol_version = 0
        self.lost = 0
        self.last_link_stats: Optional[sf_system.LinkStats] = None


class NodeEvents:
    """Callbacks of a SystemNode. Assign the ones you need; each receives the Peer first."""

    def __init__(self):
        self.on_peer_up: Optional[Callable[[Peer], None]] = None
        self.on_peer_down: Optional[Callable[[Peer], None]] = None
        self.on_restart: Optional[Callable[[Peer], None]] = None
        self.on_state_change: Optional[Callable[[Peer, int], None]] = None    # (peer, old_state)
        self.on_schema_mismatch: Optional[Callable[[Peer, int], None]] = None  # (peer, their_hash)
        self.on_link_stats: Optional[Callable[[Peer, sf_system.LinkStats], None]] = None


class HeartbeatConfig:
    """Heartbeat service settings. ``enabled`` controls sending only; peers are always tracked."""

    def __init__(self, enabled: bool = False, interval_ms: int = 1000, node_type: int = 0,
                 stats_every: int = 0, timeout_factor: int = 3):
        self.enabled = enabled
        self.interval_ms = interval_ms          # u16
        self.node_type = node_type              # u8
        self.stats_every = stats_every          # LinkStats after every Nth heartbeat (0 = off)
        self.timeout_factor = timeout_factor    # a peer is down after k x its interval


class NodeDiagnostics:
    """Reader diagnostics plus the node's own counters."""

    __slots__ = ("cnt_crc_failures", "cnt_sync_recoveries", "cnt_failed_bytes", "cnt_len_errors",
                 "cnt_seq_gaps", "cnt_system_frames", "cnt_system_rejected", "cnt_valid_frames", "rx_bytes",
                 "rx_frames", "tx_bytes", "tx_frames", "peers_dropped")

    def __init__(self, reader_diag, node):
        for name in ("cnt_crc_failures", "cnt_sync_recoveries", "cnt_failed_bytes",
                     "cnt_len_errors", "cnt_seq_gaps", "cnt_system_frames", "cnt_system_rejected",
                     "cnt_valid_frames"):
            setattr(self, name, getattr(reader_diag, name))
        self.rx_bytes = node._rx_bytes
        self.rx_frames = node._rx_frames
        self.tx_bytes = node._tx_bytes
        self.tx_frames = node._tx_frames
        self.peers_dropped = node._peers_dropped


class SystemNode:
    """A link endpoint: frame reader, transmit sequence, identity and the heartbeat service."""

    def __init__(self, config: ProfileConfig,
                 get_message_info: Optional[Callable[[int], Optional[MessageInfo]]],
                 write: Callable[[bytes], bool], *, sys_id: int = 0, comp_id: int = 0,
                 wire_hash: int = 0, max_peers: int = 16, buffer_size: int = 2048,
                 heartbeat: Optional[HeartbeatConfig] = None):
        self.config = config
        self.sys_id = sys_id & 0xFF
        self.comp_id = comp_id & 0xFF
        self.wire_hash = wire_hash & U32
        self.heartbeat = heartbeat if heartbeat is not None else HeartbeatConfig()
        self.state = sf_system.NodeState.BOOT
        self.events = NodeEvents()
        self.peers: List[Peer] = []
        self.max_peers = max_peers
        self._write = write
        self._reader = AccumulatingReader(config, get_message_info=get_message_info,
                                          buffer_size=buffer_size, deliver_system_frames=True)
        self._tx_seq = 0
        self._tx_frames = 0
        self._tx_bytes = 0
        self._rx_frames = 0
        self._rx_bytes = 0
        self._peers_dropped = 0
        self._started = False
        self._start_ms = 0
        self._hb_counter = 0
        self._hb_next = 0
        # Handlers of other system messages, by SYS_MSG_ID: fn(frame, message, tail, now_ms),
        # their capability bits, and the services' timer callbacks: fn(now_ms).
        self._handlers: Dict[int, Callable] = {}
        self._capabilities: Dict[int, int] = {}
        self._pollers: List[Callable[[int], None]] = []
        # The built-in Ping responder (conformance § 9.6); it reads no clock.
        self.respond_to_ping = True

    # -- identity and capabilities ---------------------------------------------------------

    @property
    def capabilities(self) -> int:
        """Capability bits of this node's heartbeat (set by the services it runs)."""
        caps = 0
        if self.heartbeat.stats_every > 0:
            caps |= sf_system.Capability.LINK_STATS
        for sys_msg_id, handler in self._handlers.items():
            caps |= self._capabilities.get(sys_msg_id, 0) | getattr(handler, "capability", 0)
        return caps

    def addressed_to_me(self, target_sys: int, target_comp: int) -> bool:
        """True when a message for (target_sys, target_comp) is for this node; 0 is a wildcard."""
        return (target_sys in (0, self.sys_id)) and (target_comp in (0, self.comp_id))

    def register(self, sys_msg_id: int, handler, capability: int = 0) -> None:
        """Route system message ``sys_msg_id`` to ``handler(frame, message, tail, now_ms)``
        (replacing an earlier handler of that id). ``capability`` (or a ``capability``
        attribute on the handler) is added to the heartbeat flags."""
        self._handlers[sys_msg_id] = handler
        self._capabilities[sys_msg_id] = capability

    def add_poller(self, poller: Callable[[int], None]) -> None:
        """Call ``poller(now_ms)`` from every ``poll``, after the heartbeat."""
        self._pollers.append(poller)

    # -- transmit -------------------------------------------------------------------------

    def _emit(self, frame: bytes) -> bool:
        if not self._write(frame):
            return False
        self.mark_sent(frame)
        return True

    def encode(self, msg) -> bytes:
        """Frame an application message with the node's next sequence number and identity,
        without sending it. For transports whose writes complete later (asyncio): send the
        frame yourself, then call ``mark_sent`` once it went out."""
        return encode_message(self.config, msg, seq=self._tx_seq, sys_id=self.sys_id,
                              comp_id=self.comp_id)

    def mark_sent(self, frame: bytes) -> None:
        """Count a frame from ``encode`` as sent: it used up the sequence number."""
        self._tx_seq = (self._tx_seq + 1) & 0xFF
        self._tx_frames += 1
        self._tx_bytes += len(frame)

    def send(self, msg, *, seq: Optional[int] = None) -> bool:
        """Send an application message; it shares the transmit sequence with system messages.
        Returns False (and uses no sequence number) when ``write`` would block."""
        frame = self.encode(msg) if seq is None else encode_message(
            self.config, msg, seq=seq, sys_id=self.sys_id, comp_id=self.comp_id)
        return self._emit(frame)

    def send_system(self, msg, tail: bytes = b"") -> bool:
        """Send a system message (an id-0 frame of the node's profile)."""
        frame = system_frames.encode(self.config, msg, tail=tail, seq=self._tx_seq,
                                     sys_id=self.sys_id, comp_id=self.comp_id)
        return self._emit(frame)

    # -- receive --------------------------------------------------------------------------

    def feed(self, data: bytes, now_ms: int) -> list:
        """Process received bytes; returns the application frames they completed."""
        now_ms &= U32
        self._rx_bytes += len(data)
        self._reader.add_data(bytes(data))
        frames = []
        while (frame := self._reader.try_next()) is not None:
            if not frame.valid:
                continue
            self._rx_frames += 1
            if frame.is_system:
                self._on_system(frame, now_ms)
            else:
                frames.append(frame)
        return frames

    def _on_system(self, frame, now_ms: int) -> None:
        cls = system_frames.message_class(frame.msg_id)
        if cls is None:
            return
        message, tail = system_frames.decode(frame)
        key = (frame.system_id, frame.component_id)
        if frame.msg_id == sf_system.Heartbeat.MSG_ID:
            self._on_heartbeat(key, message, now_ms)
        elif frame.msg_id == sf_system.LinkStats.MSG_ID:
            peer = self._find(key)
            if peer is not None:
                peer.last_link_stats = message
                self._fire("on_link_stats", peer, message)
        else:
            handler = self._handlers.get(frame.msg_id)
            if handler is not None:
                handler(frame, message, tail, now_ms)
            elif frame.msg_id == sf_system.Ping.MSG_ID and self.respond_to_ping:
                self._answer_ping(message, tail)

    def _answer_ping(self, ping, tail: bytes) -> None:
        """Answer a Ping for this node with a Pong echoing its time, sequence and padding (an
        empty tail when the padding does not fit this profile's Pong)."""
        if not self.addressed_to_me(ping.target_sys, ping.target_comp):
            return
        limit = system_frames.tail_limit(self.config, sf_system.Pong.MSG_ID)
        self.send_system(sf_system.Pong(t_send_us=ping.t_send_us, seq=ping.seq, max_tail=limit),
                         tail if len(tail) <= limit else b"")

    def _find(self, key) -> Optional[Peer]:
        for peer in self.peers:
            if (peer.sys_id, peer.comp_id) == key:
                return peer
        return None

    def _fire(self, name, *args) -> None:
        callback = getattr(self.events, name)
        if callback is not None:
            callback(*args)

    def _mismatch(self, their_hash: int) -> bool:
        return self.wire_hash != 0 and their_hash != 0 and their_hash != self.wire_hash

    def _on_heartbeat(self, key, hb, now_ms: int) -> None:
        peer = self._find(key)
        if peer is None:
            if len(self.peers) >= self.max_peers:
                self._peers_dropped += 1
                return
            peer = Peer(*key)
            self.peers.append(peer)
            self._record(peer, hb, now_ms)
            peer.up = True
            self._fire("on_peer_up", peer)
            if self._mismatch(hb.wire_hash):
                self._fire("on_schema_mismatch", peer, hb.wire_hash)
            return
        restart = u32_diff(hb.counter, peer.counter) < 0 or u32_diff(hb.uptime_ms, peer.uptime_ms) < 0
        if not restart and peer.up:
            peer.lost = (peer.lost + max(0, u32_diff(hb.counter, peer.counter) - 1)) & U32
        old_state, old_hash = peer.state, peer.wire_hash
        self._record(peer, hb, now_ms)
        if restart:
            self._fire("on_restart", peer)
        if peer.state != old_state:
            self._fire("on_state_change", peer, old_state)
        if hb.wire_hash != old_hash and self._mismatch(hb.wire_hash):
            self._fire("on_schema_mismatch", peer, hb.wire_hash)
        if not peer.up:
            peer.up = True
            self._fire("on_peer_up", peer)

    @staticmethod
    def _record(peer: Peer, hb, now_ms: int) -> None:
        peer.last_ms = now_ms
        peer.counter = hb.counter
        peer.uptime_ms = hb.uptime_ms
        peer.interval_ms = hb.interval_ms
        peer.state = hb.state
        peer.wire_hash = hb.wire_hash
        peer.node_type = hb.node_type
        peer.flags = hb.flags
        peer.protocol_version = hb.protocol_version

    # -- timers ---------------------------------------------------------------------------

    def poll(self, now_ms: int) -> None:
        """Run the node's timers: peer timeouts, then the heartbeat, then the services."""
        now_ms &= U32
        k = self.heartbeat.timeout_factor
        for peer in self.peers:
            if peer.up and peer.interval_ms and u32_diff(now_ms, peer.last_ms) > k * peer.interval_ms:
                peer.up = False
                self._fire("on_peer_down", peer)
        self._poll_heartbeat(now_ms)
        for poller in list(self._pollers):
            poller(now_ms)

    def _poll_heartbeat(self, now_ms: int) -> None:
        hb = self.heartbeat
        if not hb.enabled:
            return
        if not self._started:
            self._started = True
            self._start_ms = now_ms
            self._hb_next = now_ms
        late = u32_diff(now_ms, self._hb_next)
        if late < 0:
            return
        self._send_heartbeat(now_ms)
        if late >= hb.interval_ms:
            self._hb_next = (now_ms + hb.interval_ms) & U32   # no burst catch-up
        else:
            self._hb_next = (self._hb_next + hb.interval_ms) & U32

    def _send_heartbeat(self, now_ms: int) -> None:
        hb = self.heartbeat
        counter = self._hb_counter
        self._hb_counter = (counter + 1) & U32   # a skipped heartbeat still uses its number
        self.send_system(sf_system.Heartbeat(
            uptime_ms=(now_ms - self._start_ms) & U32, counter=counter, wire_hash=self.wire_hash,
            interval_ms=hb.interval_ms & 0xFFFF, protocol_version=sf_system.PROTOCOL_VERSION,
            node_type=hb.node_type & 0xFF, state=int(self.state) & 0xFF,
            flags=self.capabilities & 0xFF))
        if hb.stats_every > 0 and counter % hb.stats_every == 0:
            self.send_system(self.link_stats())

    def link_stats(self) -> "sf_system.LinkStats":
        """The node's link counters as a LinkStats message."""
        d = self._reader.diagnostics
        return sf_system.LinkStats(
            rx_bytes=self._rx_bytes & U64, tx_bytes=self._tx_bytes & U64,
            rx_frames=self._rx_frames & U32, tx_frames=self._tx_frames & U32,
            crc_failures=d.cnt_crc_failures & U32, sync_recoveries=d.cnt_sync_recoveries & U32,
            seq_gaps=d.cnt_seq_gaps & U32, len_errors=d.cnt_len_errors & U32)

    @property
    def diagnostics(self) -> NodeDiagnostics:
        """Reader diagnostics plus rx/tx and dropped-peer counters (a snapshot)."""
        return NodeDiagnostics(self._reader.diagnostics, self)
