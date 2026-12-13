// struct-frame Rust SDK client
// High-level observer-pattern interface for routing framed messages to handlers.

use std::collections::HashMap;
use crate::frame_base::{FrameMsgInfo, MessageInfo, ParserDiagnostics, StructFrameMessage};
use crate::frame_profiles::{encode_message_crc_ext, encode_message_minimal, AccumulatingReader};
use crate::sf_system::LinkStats;
use crate::system_node::{NodeConfig, NodeIo, Peer, SystemNode};

/// Subscription handle returned by `subscribe()`.
/// Call `sdk.unsubscribe(handle)` to remove the handler.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Subscription {
    pub(crate) msg_id: u16,
    pub(crate) id: usize,
}

/// A registered message handler callback.
pub type MessageHandler = Box<dyn Fn(&FrameMsgInfo) + Send + 'static>;

/// Verbose send result used by SDK send helpers.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SendResult {
    pub success: bool,
    pub attempted_bytes: usize,
    pub bytes_written: usize,
}

/// Header fields of an SDK `send` on the profiles that carry them (`None` writes 0).
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct SendOptions {
    pub seq: Option<u8>,
    pub sys_id: Option<u8>,
    pub comp_id: Option<u8>,
}

/// The link of the SDK's `SystemNode`: any `NodeIo` (a write closure, or a type that also
/// handles the node's events), boxed.
pub struct SdkNodeIo(pub Box<dyn NodeIo>);

impl NodeIo for SdkNodeIo {
    fn write(&mut self, frame: &[u8]) -> bool {
        self.0.write(frame)
    }
    fn on_peer_up(&mut self, peer: &Peer) {
        self.0.on_peer_up(peer)
    }
    fn on_peer_down(&mut self, peer: &Peer) {
        self.0.on_peer_down(peer)
    }
    fn on_restart(&mut self, peer: &Peer) {
        self.0.on_restart(peer)
    }
    fn on_state_change(&mut self, peer: &Peer, old_state: u8) {
        self.0.on_state_change(peer, old_state)
    }
    fn on_schema_mismatch(&mut self, peer: &Peer, their_hash: u32) {
        self.0.on_schema_mismatch(peer, their_hash)
    }
    fn on_link_stats(&mut self, peer: &Peer, stats: &LinkStats) {
        self.0.on_link_stats(peer, stats)
    }
}

/// The `SystemNode` an SDK owns after `enable_node`.
pub type SdkNode = SystemNode<SdkNodeIo>;

/// High-level SDK that routes incoming framed data to per-message-ID handlers.
///
/// # Example
/// ```rust,ignore
/// let sdk = StructFrameSdk::new(reader, serialization_test::get_message_info);
/// let sub = sdk.subscribe(BasicTypesMessage::MSG_ID, |frame| {
///     let msg = BasicTypesMessage::unpack(&frame.msg_data).unwrap();
///     println!("received regular_int={}", msg.regular_int);
/// });
/// sdk.inject_data(&raw_bytes);
/// sdk.unsubscribe(sub);
/// ```
pub struct StructFrameSdk {
    handlers: HashMap<u16, Vec<(usize, MessageHandler)>>,
    reader: AccumulatingReader,
    next_id: usize,
    get_message_info: Box<dyn Fn(u16) -> Option<MessageInfo>>,
    node: Option<SdkNode>,
    now_ms: u32,
}

impl StructFrameSdk {
    /// Create a new SDK backed by `reader` for frame parsing.
    ///
    /// * `reader` — an `AccumulatingReader` already configured for the desired
    ///   profile (e.g. `new_standard_reader(4096)`).
    /// * `get_message_info` — the generated per-package `get_message_info`
    ///   function, used to validate frame CRCs and look up payload sizes.
    pub fn new(
        reader: AccumulatingReader,
        get_message_info: impl Fn(u16) -> Option<MessageInfo> + 'static,
    ) -> Self {
        StructFrameSdk {
            handlers: HashMap::new(),
            reader,
            next_id: 0,
            get_message_info: Box::new(get_message_info),
            node: None,
            now_ms: 0,
        }
    }

    /// Run a `SystemNode` (heartbeat, peer tracking) on this SDK's link, on the reader's
    /// profile. From now on received bytes go through the node: system messages are handled
    /// by it before any handler lookup, and application frames are dispatched as before.
    /// The node writes its frames, and `send_via_node` writes application messages, through
    /// `io`. Its timers run in `poll`. Enable it before injecting data: bytes still
    /// buffered in the SDK's own reader are not handed over.
    pub fn enable_node(&mut self, settings: NodeConfig, io: impl NodeIo + 'static) -> &mut SdkNode {
        let config = *self.reader.config();
        self.node.insert(SystemNode::new(config, |_| None, SdkNodeIo(Box::new(io)), settings))
    }

    /// The SDK's `SystemNode`, if `enable_node` was called.
    pub fn node(&self) -> Option<&SdkNode> {
        self.node.as_ref()
    }

    /// The SDK's `SystemNode`, mutably (state, heartbeat settings, peers, `send_system`).
    pub fn node_mut(&mut self) -> Option<&mut SdkNode> {
        self.node.as_mut()
    }

    /// Run the node's timers (peer timeouts, heartbeats) at `now_ms`, a u32 millisecond
    /// clock that may wrap. `inject_data` and `push_byte` stamp received heartbeats with the
    /// time of the last `poll`; `inject_data_at` takes the time explicitly. Without a node
    /// this only records the time.
    pub fn poll(&mut self, now_ms: u32) {
        self.now_ms = now_ms;
        if let Some(node) = self.node.as_mut() {
            node.poll(now_ms);
        }
    }

    /// Reader diagnostics (the node's reader once `enable_node` was called).
    pub fn diagnostics(&self) -> ParserDiagnostics {
        match &self.node {
            Some(node) => node.diagnostics().reader,
            None => self.reader.diagnostics(),
        }
    }

    /// Register a handler for all incoming frames with the given `msg_id`.
    ///
    /// Returns a `Subscription` that can be passed to `unsubscribe()`.
    pub fn subscribe(
        &mut self,
        msg_id: u16,
        handler: impl Fn(&FrameMsgInfo) + Send + 'static,
    ) -> Subscription {
        let id = self.next_id;
        self.next_id += 1;
        self.handlers
            .entry(msg_id)
            .or_default()
            .push((id, Box::new(handler)));
        Subscription { msg_id, id }
    }

    /// Remove the handler identified by `subscription`.
    pub fn unsubscribe(&mut self, subscription: Subscription) {
        if let Some(handlers) = self.handlers.get_mut(&subscription.msg_id) {
            handlers.retain(|(id, _)| *id != subscription.id);
        }
    }

    /// Feed raw bytes into the internal buffer.
    ///
    /// All complete frames found in the buffer are parsed and dispatched to
    /// any registered handlers for their `msg_id`.  Partial frames remain in
    /// the internal buffer and will be processed when more data arrives.
    pub fn inject_data(&mut self, data: &[u8]) {
        if let Some(node) = self.node.as_mut() {
            for f in node.feed_with(data, self.now_ms, self.get_message_info.as_ref()) {
                self.dispatch(f);
            }
            return;
        }
        self.reader.add_data(data);
        loop {
            let frame = self.reader.try_next(self.get_message_info.as_ref());
            match frame {
                None => break,
                Some(f) => {
                    if f.valid {
                        self.dispatch(f);
                    }
                }
            }
        }
    }

    /// `inject_data` at time `now_ms` (the time the node records for received heartbeats).
    pub fn inject_data_at(&mut self, data: &[u8], now_ms: u32) {
        self.now_ms = now_ms;
        self.inject_data(data);
    }

    /// Feed one byte into the internal buffer.
    ///
    /// If the byte completes a frame the frame is dispatched to registered
    /// handlers.  Returns `true` when at least one frame was dispatched.
    pub fn push_byte(&mut self, byte: u8) -> bool {
        if let Some(node) = self.node.as_mut() {
            let frames = node.feed_with(&[byte], self.now_ms, self.get_message_info.as_ref());
            let any = !frames.is_empty();
            for f in frames {
                self.dispatch(f);
            }
            return any;
        }
        match self.reader.push_byte(byte, self.get_message_info.as_ref()) {
            None => false,
            Some(f) => {
                if f.valid {
                    self.dispatch(f);
                    true
                } else {
                    false
                }
            }
        }
    }

    /// Encode `msg` on the reader's profile, with the sequence number and system/component
    /// ids of `options` where the profile has those fields, and send it through `send`
    /// (which returns the number of bytes written). Fails without writing when the message
    /// cannot be encoded on this profile.
    pub fn send<M, F>(&self, msg: &M, options: SendOptions, send: F) -> SendResult
    where
        M: StructFrameMessage,
        F: FnMut(&[u8]) -> usize,
    {
        let config = self.reader.config();
        let mut buffer = vec![0u8; config.overhead() + M::MAX_SIZE];
        let len = if config.payload.has_crc {
            encode_message_crc_ext(
                config,
                &mut buffer,
                msg,
                options.seq.unwrap_or(0),
                options.sys_id.unwrap_or(0),
                options.comp_id.unwrap_or(0),
            )
        } else {
            encode_message_minimal(config, &mut buffer, msg)
        };
        if len == 0 {
            return SendResult { success: false, attempted_bytes: 0, bytes_written: 0 };
        }
        self.send_framed(&buffer[..len], send)
    }

    /// Send `msg` through the node (its link, sequence counter and ids, shared with its
    /// system messages). False when the write would block or no node is enabled.
    pub fn send_via_node<M: StructFrameMessage>(&mut self, msg: &M) -> bool {
        match self.node.as_mut() {
            Some(node) => node.send(msg),
            None => false,
        }
    }

    /// Send already-framed bytes through a transport closure.
    ///
    /// The transport closure must return the number of bytes actually written.
    pub fn send_framed<F>(&self, frame: &[u8], mut send: F) -> SendResult
    where
        F: FnMut(&[u8]) -> usize,
    {
        let attempted = frame.len();
        let written = send(frame);
        SendResult {
            success: written == attempted,
            attempted_bytes: attempted,
            bytes_written: written,
        }
    }

    /// Alias for `send_framed` when forwarding complete frame bytes unchanged.
    pub fn send_direct<F>(&self, frame: &[u8], send: F) -> SendResult
    where
        F: FnMut(&[u8]) -> usize,
    {
        self.send_framed(frame, send)
    }

    fn dispatch(&self, frame: FrameMsgInfo) {
        if let Some(handlers) = self.handlers.get(&frame.msg_id) {
            for (_, handler) in handlers {
                handler(&frame);
            }
        }
    }
}
