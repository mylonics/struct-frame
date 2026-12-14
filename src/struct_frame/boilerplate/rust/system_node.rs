// SystemNode: one endpoint of a struct-frame link, with the heartbeat service.
//
// The node is sans-IO. It owns a frame reader (system messages delivered), the transmit
// sequence counter and the node's `(sys_id, comp_id)`; the application gives it received
// bytes (`feed`), drives its timers (`poll`) and supplies a `NodeIo` whose `write` returns
// false when the link would block. The node never reads a clock: every call takes the time in
// milliseconds as a u32, and all time and counter arithmetic is wrap-safe (`u32_diff`), so a
// 32-bit tick counter works.
//
// Application frames pass through `feed`; system messages go to the node's services. The
// heartbeat service sends `Heartbeat` (and optionally `LinkStats`) every `interval_ms` once
// enabled, and tracks the heartbeats of the peers it hears whether or not it sends its own.
// The behaviour is specified in conformance section 9.5; every runtime implements it
// identically and `tests/test_node_cross_lang.py` compares them.

use alloc::{boxed::Box, vec::Vec};

use crate::frame_base::{FrameMsgInfo, MessageInfo, ParserDiagnostics, StructFrameMessage};
use crate::frame_profiles::{
    encode_message_crc_ext, encode_message_minimal, AccumulatingReader, MessageInfoFn, ProfileConfig,
};
use crate::sf_system::{self, Capability, Heartbeat, LinkStats, NodeState, Ping, Pong, PROTOCOL_VERSION};
use crate::system_frames;

/// Signed `a - b` of two u32 values (times or counters that may have wrapped).
#[inline]
pub fn u32_diff(a: u32, b: u32) -> i32 {
    a.wrapping_sub(b) as i32
}

/// What the node knows about a node it hears heartbeats from.
#[derive(Debug, Clone, Default)]
pub struct Peer {
    pub sys_id: u8,
    pub comp_id: u8,
    /// True between `peer_up` and `peer_down`.
    pub up: bool,
    /// Time of the last heartbeat heard from the peer.
    pub last_ms: u32,
    pub counter: u32,
    pub uptime_ms: u32,
    /// The peer's advertised heartbeat interval (0: it never times out).
    pub interval_ms: u16,
    pub state: u8,
    pub wire_hash: u32,
    pub node_type: u8,
    pub flags: u8,
    pub protocol_version: u8,
    /// Heartbeats missed while the peer was up (gaps in its counter, wraps).
    pub lost: u32,
    /// The last LinkStats the peer sent.
    pub last_link_stats: Option<LinkStats>,
}

impl Peer {
    fn new(sys_id: u8, comp_id: u8) -> Self {
        Peer { sys_id, comp_id, ..Default::default() }
    }

    fn record(&mut self, hb: &Heartbeat, now_ms: u32) {
        self.last_ms = now_ms;
        self.counter = hb.counter;
        self.uptime_ms = hb.uptime_ms;
        self.interval_ms = hb.interval_ms;
        self.state = hb.state;
        self.wire_hash = hb.wire_hash;
        self.node_type = hb.node_type;
        self.flags = hb.flags;
        self.protocol_version = hb.protocol_version;
    }
}

/// The node's link and its events. `write` sends one complete frame and returns false when
/// the link would block; the events default to doing nothing. A closure
/// `FnMut(&[u8]) -> bool` is a `NodeIo` with no events.
pub trait NodeIo {
    /// Write one frame; false means "would block" (the frame is not sent).
    fn write(&mut self, frame: &[u8]) -> bool;
    /// A peer was heard for the first time, or again after going down.
    fn on_peer_up(&mut self, _peer: &Peer) {}
    /// A peer missed `timeout_factor` x its interval.
    fn on_peer_down(&mut self, _peer: &Peer) {}
    /// A peer's counter or uptime went backwards (the peer record already holds the new values).
    fn on_restart(&mut self, _peer: &Peer) {}
    /// A peer's state changed from `old_state` to `peer.state`.
    fn on_state_change(&mut self, _peer: &Peer, _old_state: u8) {}
    /// A peer reports a wire hash that differs from this node's (both non-zero).
    fn on_schema_mismatch(&mut self, _peer: &Peer, _their_hash: u32) {}
    /// A peer sent LinkStats (also stored in `peer.last_link_stats`).
    fn on_link_stats(&mut self, _peer: &Peer, _stats: &LinkStats) {}
}

impl<F: FnMut(&[u8]) -> bool> NodeIo for F {
    fn write(&mut self, frame: &[u8]) -> bool {
        self(frame)
    }
}

/// Heartbeat service settings. `enabled` controls sending only; peers are always tracked.
#[derive(Debug, Clone, Copy)]
pub struct HeartbeatConfig {
    pub enabled: bool,
    pub interval_ms: u16,
    pub node_type: u8,
    /// LinkStats after every Nth heartbeat (0 = off).
    pub stats_every: u32,
    /// A peer is down after k x its interval.
    pub timeout_factor: u32,
}

impl Default for HeartbeatConfig {
    fn default() -> Self {
        HeartbeatConfig { enabled: false, interval_ms: 1000, node_type: 0, stats_every: 0, timeout_factor: 3 }
    }
}

/// Settings of a `SystemNode`; `Default` gives the defaults every runtime shares.
#[derive(Debug, Clone, Copy)]
pub struct NodeConfig {
    pub sys_id: u8,
    pub comp_id: u8,
    /// Fingerprint of the application's message set (0 = unknown); heartbeats report it.
    pub wire_hash: u32,
    /// Peer table capacity; a new peer beyond it is counted in `peers_dropped`.
    pub max_peers: usize,
    /// Reader buffer size.
    pub buffer_size: usize,
    pub heartbeat: HeartbeatConfig,
}

impl Default for NodeConfig {
    fn default() -> Self {
        NodeConfig {
            sys_id: 0,
            comp_id: 0,
            wire_hash: 0,
            max_peers: 16,
            buffer_size: 2048,
            heartbeat: HeartbeatConfig::default(),
        }
    }
}

/// Reader diagnostics plus the node's own counters.
#[derive(Debug, Clone, Copy, Default)]
pub struct NodeDiagnostics {
    pub reader: ParserDiagnostics,
    pub rx_bytes: u64,
    pub rx_frames: u32,
    pub tx_bytes: u64,
    pub tx_frames: u32,
    pub peers_dropped: u32,
}

/// Handler of a system message other than Heartbeat and LinkStats:
/// `(node, frame, now_ms)`; `system_frames::split` / `decode` read the message and its tail.
/// Handlers are `Send` so a node whose `NodeIo` is `Send` can move between threads.
pub type SystemHandler<I> = Box<dyn FnMut(&mut SystemNode<I>, &FrameMsgInfo, u32) + Send>;

/// Timer callback of a service: `(node, now_ms)`, run by every `poll` after the heartbeat.
pub type SystemPoller<I> = Box<dyn FnMut(&mut SystemNode<I>, u32) + Send>;

struct Registration<I: NodeIo> {
    sys_msg_id: u16,
    capability: u8,
    handler: Option<SystemHandler<I>>,
}

/// A link endpoint: frame reader, transmit sequence, identity and the heartbeat service.
pub struct SystemNode<I: NodeIo> {
    config: ProfileConfig,
    get_message_info: MessageInfoFn,
    io: I,
    reader: AccumulatingReader,
    /// This node's system id (the profile's header field, where it has one).
    pub sys_id: u8,
    /// This node's component id.
    pub comp_id: u8,
    /// This node's wire hash (0 = unknown).
    pub wire_hash: u32,
    /// The `state` field of this node's heartbeats (a `NodeState` value).
    pub state: u8,
    /// Heartbeat service settings.
    pub heartbeat: HeartbeatConfig,
    peers: Vec<Peer>,
    max_peers: usize,
    handlers: Vec<Registration<I>>,
    pollers: Vec<Option<SystemPoller<I>>>,
    /// Answer Pings for this node with Pongs (conformance § 9.6; on by default). A handler
    /// registered for `Ping` replaces the built-in responder.
    pub respond_to_ping: bool,
    tx_buf: Vec<u8>,
    tx_seq: u8,
    tx_frames: u32,
    tx_bytes: u64,
    rx_frames: u32,
    rx_bytes: u64,
    peers_dropped: u32,
    started: bool,
    start_ms: u32,
    hb_counter: u32,
    hb_next: u32,
}

impl<I: NodeIo> SystemNode<I> {
    /// A node on `config` that decodes application frames with `get_message_info` and
    /// writes through `io`.
    pub fn new(config: ProfileConfig, get_message_info: MessageInfoFn, io: I, settings: NodeConfig) -> Self {
        let mut reader = AccumulatingReader::new(config, settings.buffer_size);
        reader.set_deliver_system_frames(true);
        SystemNode {
            config,
            get_message_info,
            io,
            reader,
            sys_id: settings.sys_id,
            comp_id: settings.comp_id,
            wire_hash: settings.wire_hash,
            state: NodeState::BOOT as u8,
            heartbeat: settings.heartbeat,
            peers: Vec::new(),
            max_peers: settings.max_peers,
            handlers: Vec::new(),
            pollers: Vec::new(),
            respond_to_ping: true,
            tx_buf: Vec::new(),
            tx_seq: 0,
            tx_frames: 0,
            tx_bytes: 0,
            rx_frames: 0,
            rx_bytes: 0,
            peers_dropped: 0,
            started: false,
            start_ms: 0,
            hb_counter: 0,
            hb_next: 0,
        }
    }

    /// The node's link.
    pub fn io(&self) -> &I {
        &self.io
    }

    /// The node's link, mutably.
    pub fn io_mut(&mut self) -> &mut I {
        &mut self.io
    }

    /// The peers heard so far, in the order they were first heard.
    pub fn peers(&self) -> &[Peer] {
        &self.peers
    }

    // -- identity and capabilities ---------------------------------------------------------

    /// Capability bits of this node's heartbeat (set by the services it runs).
    pub fn capabilities(&self) -> u8 {
        let mut caps = 0u8;
        if self.heartbeat.stats_every > 0 {
            caps |= Capability::LINK_STATS as u8;
        }
        for r in &self.handlers {
            caps |= r.capability;
        }
        caps
    }

    /// True when a message for `(target_sys, target_comp)` is for this node; 0 is a wildcard.
    pub fn addressed_to_me(&self, target_sys: u8, target_comp: u8) -> bool {
        (target_sys == 0 || target_sys == self.sys_id) && (target_comp == 0 || target_comp == self.comp_id)
    }

    /// Route system message `sys_msg_id` to `handler`, replacing any previous one;
    /// `capability` bits are added to the heartbeat flags.
    pub fn register(&mut self, sys_msg_id: u16, capability: u8, handler: SystemHandler<I>) {
        self.handlers.retain(|r| r.sys_msg_id != sys_msg_id);
        self.handlers.push(Registration { sys_msg_id, capability, handler: Some(handler) });
    }

    /// Call `poller(node, now_ms)` from every `poll`, after the heartbeat (in the order the
    /// pollers were added).
    pub fn add_poller(&mut self, poller: SystemPoller<I>) {
        self.pollers.push(Some(poller));
    }

    /// The profile this node runs on.
    pub fn config(&self) -> &ProfileConfig {
        &self.config
    }

    // -- transmit -------------------------------------------------------------------------

    fn emit(&mut self, len: usize) -> bool {
        if len == 0 || !self.io.write(&self.tx_buf[..len]) {
            return false;
        }
        self.tx_seq = self.tx_seq.wrapping_add(1);
        self.tx_frames = self.tx_frames.wrapping_add(1);
        self.tx_bytes = self.tx_bytes.wrapping_add(len as u64);
        true
    }

    fn reserve_tx(&mut self, payload: usize) {
        let need = self.config.overhead() + payload;
        if self.tx_buf.len() < need {
            self.tx_buf.resize(need, 0);
        }
    }

    /// Send an application message; it shares the transmit sequence with system messages.
    /// Returns false (and uses no sequence number) when `write` would block or the message
    /// cannot be encoded on this profile.
    pub fn send<M: StructFrameMessage>(&mut self, msg: &M) -> bool {
        self.reserve_tx(M::MAX_SIZE);
        let len = if self.config.payload.has_crc {
            encode_message_crc_ext(&self.config, &mut self.tx_buf, msg, self.tx_seq, self.sys_id, self.comp_id)
        } else {
            encode_message_minimal(&self.config, &mut self.tx_buf, msg)
        };
        self.emit(len)
    }

    /// Send a system message (an id-0 frame of the node's profile) with an optional tail.
    /// Returns false when `write` would block or the message cannot be encoded
    /// (see `system_frames::encode`).
    pub fn send_system<M: StructFrameMessage>(&mut self, msg: &M, tail: &[u8]) -> bool {
        self.reserve_tx(1 + M::MAX_SIZE + tail.len());
        let len = system_frames::encode(
            &self.config, &mut self.tx_buf, msg, tail, self.tx_seq, self.sys_id, self.comp_id,
        );
        self.emit(len)
    }

    // -- receive --------------------------------------------------------------------------

    /// Process received bytes; returns the application frames they completed.
    pub fn feed(&mut self, data: &[u8], now_ms: u32) -> Vec<FrameMsgInfo> {
        let get_info = self.get_message_info;
        self.feed_with(data, now_ms, &get_info)
    }

    /// `feed` with a message-info function other than the one given to `new` (for owners,
    /// such as `StructFrameSdk`, that keep their own boxed lookup).
    pub fn feed_with(
        &mut self,
        data: &[u8],
        now_ms: u32,
        get_message_info: &dyn Fn(u16) -> Option<MessageInfo>,
    ) -> Vec<FrameMsgInfo> {
        self.rx_bytes = self.rx_bytes.wrapping_add(data.len() as u64);
        self.reader.add_data(data);
        let mut frames = Vec::new();
        while let Some(frame) = self.reader.try_next(get_message_info) {
            if !frame.valid {
                continue;
            }
            self.rx_frames = self.rx_frames.wrapping_add(1);
            if frame.is_system {
                self.on_system(&frame, now_ms);
            } else {
                frames.push(frame);
            }
        }
        frames
    }

    fn on_system(&mut self, frame: &FrameMsgInfo, now_ms: u32) {
        let key = (frame.system_id, frame.component_id);
        if frame.msg_id == Heartbeat::MSG_ID {
            if let Some((hb, _)) = system_frames::decode::<Heartbeat>(frame) {
                self.on_heartbeat(key, &hb, now_ms);
            }
        } else if frame.msg_id == LinkStats::MSG_ID {
            if let Some((stats, _)) = system_frames::decode::<LinkStats>(frame) {
                if let Some(i) = self.find(key) {
                    let peer = &mut self.peers[i];
                    peer.last_link_stats = Some(stats.clone());
                    self.io.on_link_stats(&self.peers[i], &stats);
                }
            }
        } else if sf_system::get_message_info(frame.msg_id).is_some() {
            let Some(i) = self.handlers.iter().position(|r| r.sys_msg_id == frame.msg_id) else {
                if frame.msg_id == Ping::MSG_ID && self.respond_to_ping {
                    if let Some((ping, tail)) = system_frames::decode::<Ping>(frame) {
                        self.answer_ping(&ping, &tail);
                    }
                }
                return;
            };
            // The handler gets the node mutably, so it is taken out while it runs.
            if let Some(mut handler) = self.handlers[i].handler.take() {
                handler(self, frame, now_ms);
                if let Some(r) = self.handlers.iter_mut().find(|r| r.sys_msg_id == frame.msg_id && r.handler.is_none()) {
                    r.handler = Some(handler);
                }
            }
        }
    }

    /// Answer a Ping for this node with a Pong echoing its time, sequence and padding (an
    /// empty tail when the padding does not fit this profile's Pong).
    fn answer_ping(&mut self, ping: &Ping, tail: &[u8]) {
        if !self.addressed_to_me(ping.target_sys, ping.target_comp) {
            return;
        }
        let limit = system_frames::tail_limit(&self.config, Pong::MSG_ID);
        let pong = Pong { t_send_us: ping.t_send_us, seq: ping.seq, max_tail: limit as u16 };
        let tail: &[u8] = if tail.len() <= limit { tail } else { &[] };
        self.send_system(&pong, tail);
    }

    fn find(&self, key: (u8, u8)) -> Option<usize> {
        self.peers.iter().position(|p| (p.sys_id, p.comp_id) == key)
    }

    fn mismatch(&self, their_hash: u32) -> bool {
        self.wire_hash != 0 && their_hash != 0 && their_hash != self.wire_hash
    }

    fn on_heartbeat(&mut self, key: (u8, u8), hb: &Heartbeat, now_ms: u32) {
        let mismatch = self.mismatch(hb.wire_hash);
        let Some(i) = self.find(key) else {
            if self.peers.len() >= self.max_peers {
                self.peers_dropped = self.peers_dropped.wrapping_add(1);
                return;
            }
            let mut peer = Peer::new(key.0, key.1);
            peer.record(hb, now_ms);
            peer.up = true;
            self.peers.push(peer);
            let peer = &self.peers[self.peers.len() - 1];
            self.io.on_peer_up(peer);
            if mismatch {
                self.io.on_schema_mismatch(peer, hb.wire_hash);
            }
            return;
        };
        let peer = &mut self.peers[i];
        let restart = u32_diff(hb.counter, peer.counter) < 0 || u32_diff(hb.uptime_ms, peer.uptime_ms) < 0;
        if !restart && peer.up {
            let missed = (u32_diff(hb.counter, peer.counter) as i64 - 1).max(0) as u32;
            peer.lost = peer.lost.wrapping_add(missed);
        }
        let (old_state, old_hash) = (peer.state, peer.wire_hash);
        peer.record(hb, now_ms);
        let peer = &self.peers[i];
        if restart {
            self.io.on_restart(peer);
        }
        if peer.state != old_state {
            self.io.on_state_change(peer, old_state);
        }
        if hb.wire_hash != old_hash && mismatch {
            self.io.on_schema_mismatch(peer, hb.wire_hash);
        }
        if !self.peers[i].up {
            self.peers[i].up = true;
            self.io.on_peer_up(&self.peers[i]);
        }
    }

    // -- timers ---------------------------------------------------------------------------

    /// Run the node's timers: peer timeouts, then the heartbeat, then the services' pollers.
    pub fn poll(&mut self, now_ms: u32) {
        let k = self.heartbeat.timeout_factor as i64;
        for peer in self.peers.iter_mut() {
            if peer.up
                && peer.interval_ms != 0
                && u32_diff(now_ms, peer.last_ms) as i64 > k * peer.interval_ms as i64
            {
                peer.up = false;
                self.io.on_peer_down(peer);
            }
        }
        self.poll_heartbeat(now_ms);
        // A poller gets the node mutably, so it is taken out while it runs; pollers added
        // meanwhile first run at the next poll.
        let count = self.pollers.len();
        for i in 0..count {
            if let Some(mut poller) = self.pollers[i].take() {
                poller(self, now_ms);
                self.pollers[i] = Some(poller);
            }
        }
    }

    fn poll_heartbeat(&mut self, now_ms: u32) {
        let hb = self.heartbeat;
        if !hb.enabled {
            return;
        }
        if !self.started {
            self.started = true;
            self.start_ms = now_ms;
            self.hb_next = now_ms;
        }
        let late = u32_diff(now_ms, self.hb_next);
        if late < 0 {
            return;
        }
        self.send_heartbeat(now_ms);
        if late >= hb.interval_ms as i32 {
            self.hb_next = now_ms.wrapping_add(hb.interval_ms as u32); // no burst catch-up
        } else {
            self.hb_next = self.hb_next.wrapping_add(hb.interval_ms as u32);
        }
    }

    fn send_heartbeat(&mut self, now_ms: u32) {
        let hb = self.heartbeat;
        let counter = self.hb_counter;
        self.hb_counter = counter.wrapping_add(1); // a skipped heartbeat still uses its number
        let msg = Heartbeat {
            uptime_ms: now_ms.wrapping_sub(self.start_ms),
            counter,
            wire_hash: self.wire_hash,
            interval_ms: hb.interval_ms,
            protocol_version: PROTOCOL_VERSION,
            node_type: hb.node_type,
            state: self.state,
            flags: self.capabilities(),
        };
        self.send_system(&msg, &[]);
        if counter.checked_rem(hb.stats_every) == Some(0) {
            let stats = self.link_stats();
            self.send_system(&stats, &[]);
        }
    }

    /// The node's link counters as a LinkStats message.
    pub fn link_stats(&self) -> LinkStats {
        let d = self.reader.diagnostics();
        LinkStats {
            rx_bytes: self.rx_bytes,
            tx_bytes: self.tx_bytes,
            rx_frames: self.rx_frames,
            tx_frames: self.tx_frames,
            crc_failures: d.cnt_crc_failures,
            sync_recoveries: d.cnt_sync_recoveries,
            seq_gaps: d.cnt_seq_gaps,
            len_errors: d.cnt_len_errors,
        }
    }

    /// Reader diagnostics plus rx/tx and dropped-peer counters (a snapshot).
    pub fn diagnostics(&self) -> NodeDiagnostics {
        NodeDiagnostics {
            reader: self.reader.diagnostics(),
            rx_bytes: self.rx_bytes,
            rx_frames: self.rx_frames,
            tx_bytes: self.tx_bytes,
            tx_frames: self.tx_frames,
            peers_dropped: self.peers_dropped,
        }
    }
}
