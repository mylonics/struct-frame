/* Struct-frame boilerplate: SystemNode, one endpoint of a link, with the heartbeat service.
 *
 * The node is sans-IO. It owns a frame reader (system messages delivered), the transmit
 * sequence counter and the node's (sys_id, comp_id); the application gives it received bytes
 * (feed), drives its timers (poll) and supplies a write callback that returns false when the
 * link would block. The node never reads a clock: every call takes the time in milliseconds,
 * and all time and counter arithmetic is wrap-safe u32 (u32_diff), so a 32-bit tick counter
 * works.
 *
 * Application frames pass through feed; system messages go to the node's services. The
 * heartbeat service sends Heartbeat (and optionally LinkStats) every interval_ms once enabled,
 * and tracks the heartbeats of the peers it hears whether or not it sends its own. The
 * behaviour is specified in conformance section 9.5; every runtime implements it identically
 * and tests/test_node_cross_lang.py compares them.
 *
 * No heap and no virtual functions: the peer table and the reader's buffer are members sized
 * by template parameters, frames are encoded into a stack buffer sized for the message being
 * sent, and callbacks are plain function pointers sharing one context pointer.
 *
 *   static bool uart_write(void* ctx, const uint8_t* data, size_t len) { ... }
 *
 *   structframe::NodeCallbacks cb;
 *   cb.write = uart_write;
 *   structframe::SystemNode<structframe::ProfileNetworkConfig> node(mypkg::get_message_info, cb, 1, 1);
 *   node.heartbeat.enabled = true;
 *   node.feed(rx, rx_len, now_ms, [](const structframe::FrameMsgInfo& f) { ... });
 *   node.poll(now_ms);
 *
 * The node needs the system-frame support: it does not compile with SF_DISABLE_SYSTEM_FRAMES.
 */

#pragma once

#include <cstddef>
#include <cstdint>

#include "frame_profiles.hpp"
#include "sf_system.structframe.hpp"

#if !SF_SYSTEM_FRAMES_ENABLED
#error "sf_node.hpp needs system frames (heartbeats are system messages): do not define SF_DISABLE_SYSTEM_FRAMES"
#endif

namespace structframe {

/** Signed a - b of two u32 values (times or counters that may have wrapped). */
constexpr int32_t u32_diff(uint32_t a, uint32_t b) { return static_cast<int32_t>(a - b); }

/** What the node knows about a node it hears heartbeats from. */
struct Peer {
  uint8_t sys_id = 0;
  uint8_t comp_id = 0;
  bool up = false;
  uint32_t last_ms = 0;  // when its last heartbeat arrived
  uint32_t counter = 0;
  uint32_t uptime_ms = 0;
  uint16_t interval_ms = 0;  // its advertised heartbeat period (0 = never times out)
  uint8_t state = 0;
  uint32_t wire_hash = 0;
  uint8_t node_type = 0;
  uint8_t flags = 0;
  uint8_t protocol_version = 0;
  uint32_t lost = 0;               // heartbeats missed while up (u32, wraps)
  bool has_link_stats = false;     // last_link_stats holds a received LinkStats
  sf_system::LinkStats last_link_stats{};
};

/**
 * Callbacks of a SystemNode: plain function pointers, each given ctx first. write is required
 * (it returns false when the link would block: the frame is then not sent and uses no sequence
 * number); the events are optional (null = not interested).
 */
struct NodeCallbacks {
  void* ctx = nullptr;
  bool (*write)(void* ctx, const uint8_t* data, size_t len) = nullptr;
  void (*on_peer_up)(void* ctx, const Peer& peer) = nullptr;
  void (*on_peer_down)(void* ctx, const Peer& peer) = nullptr;
  void (*on_restart)(void* ctx, const Peer& peer) = nullptr;
  void (*on_state_change)(void* ctx, const Peer& peer, uint8_t old_state) = nullptr;
  void (*on_schema_mismatch)(void* ctx, const Peer& peer, uint32_t their_hash) = nullptr;
  void (*on_link_stats)(void* ctx, const Peer& peer, const sf_system::LinkStats& stats) = nullptr;
  /** A system message no service of the node handles (e.g. a vendor id 0xF0-0xFF); the frame
   * is valid until the callback returns. Use system_frames::tail() for its tail. */
  void (*on_system)(void* ctx, const FrameMsgInfo& frame, uint32_t now_ms) = nullptr;
};

/** Heartbeat service settings. enabled controls sending only; peers are always tracked. */
struct HeartbeatConfig {
  bool enabled = false;
  uint16_t interval_ms = 1000;
  uint8_t node_type = 0;
  uint32_t stats_every = 0;     // LinkStats after every Nth heartbeat (0 = off)
  uint32_t timeout_factor = 3;  // a peer is down after k x its advertised interval
};

/** Reader diagnostics plus the node's own counters (a snapshot). */
struct NodeDiagnostics : ParserDiagnostics {
  uint64_t rx_bytes = 0;
  uint32_t rx_frames = 0;  // valid frames, application and system
  uint64_t tx_bytes = 0;
  uint32_t tx_frames = 0;
  uint32_t peers_dropped = 0;  // new peers ignored because the table was full
};

/**
 * A link endpoint: frame reader, transmit sequence, identity and the heartbeat service.
 *
 * Template parameters:
 *   Config           - the frame profile (ProfileStandardConfig, ...)
 *   MaxPeers         - peer table capacity (max_peers can lower it at run time)
 *   BufferSize       - the reader's internal buffer for frames split across feed() calls
 *   GetMessageInfoFn - type of the application's message-info callback
 */
template <typename Config, size_t MaxPeers = 16, size_t BufferSize = 1024,
          typename GetMessageInfoFn = MessageInfoFn>
class SystemNode {
  static_assert(MaxPeers > 0, "SystemNode needs room for at least one peer");

 public:
  using Reader = AccumulatingReader<Config, BufferSize, GetMessageInfoFn>;

  /** Node identity; the node's frames carry them on profiles that have the fields. */
  uint8_t sys_id;
  uint8_t comp_id;
  /** Fingerprint of the application's message set, sent in heartbeats (0 = unknown). */
  uint32_t wire_hash;
  /** Heartbeat settings; may be changed between calls. */
  HeartbeatConfig heartbeat;
  /** The state field of this node's heartbeats; the application changes it. */
  sf_system::NodeState state = sf_system::NodeState::Boot;
  /** Write callback and events. */
  NodeCallbacks callbacks;
  /** Run-time limit of the peer table, at most MaxPeers. */
  size_t max_peers = MaxPeers;

  SystemNode(GetMessageInfoFn get_message_info, const NodeCallbacks& cb, uint8_t sys = 0, uint8_t comp = 0,
             uint32_t hash = 0, const HeartbeatConfig& hb = HeartbeatConfig{})
      : sys_id(sys), comp_id(comp), wire_hash(hash), heartbeat(hb), callbacks(cb), reader_(get_message_info) {
    reader_.set_deliver_system_frames(true);
  }

  // -- identity and capabilities ---------------------------------------------------------

  /** Capability bits of this node's heartbeat (set by the services it runs). */
  uint8_t capabilities() const {
    uint8_t caps = 0;
    if (heartbeat.stats_every > 0) caps |= static_cast<uint8_t>(sf_system::Capability::LinkStats);
    return caps;
  }

  /** True when a message for (target_sys, target_comp) is for this node; 0 is a wildcard. */
  bool addressed_to_me(uint8_t target_sys, uint8_t target_comp) const {
    return (target_sys == 0 || target_sys == sys_id) && (target_comp == 0 || target_comp == comp_id);
  }

  // -- transmit -------------------------------------------------------------------------

  /**
   * Send an application message; it shares the transmit sequence with system messages.
   * Returns false (and uses no sequence number) when write would block or the message cannot
   * be encoded for this profile.
   */
  template <FramedMessage T>
  bool send(const T& msg) {
    return send(msg, tx_seq_);
  }

  /** send() with an explicit sequence number (the counter still advances on success). */
  template <FramedMessage T>
  bool send(const T& msg, uint8_t seq) {
    uint8_t buf[Config::overhead + T::MAX_SIZE];
    size_t n;
    if constexpr (Config::has_length || Config::has_crc) {
      n = FrameEncoderWithCrc<Config>::encode(buf, sizeof(buf), msg, seq, sys_id, comp_id);
    } else {
      (void)seq;
      n = FrameEncoderMinimal<Config>::encode(buf, sizeof(buf), msg);
    }
    return n > 0 && emit(buf, n);
  }

  /**
   * Send a system message (sf_system::Heartbeat, ...) as an id-0 frame of the node's profile.
   * Returns false when write would block or the message cannot be encoded.
   */
  template <FramedMessage T>
  bool send_system(const T& msg) {
    uint8_t buf[Config::overhead + 1 + T::MAX_SIZE];
    size_t n = system_frames::encode<Config>(buf, sizeof(buf), msg, nullptr, 0, tx_seq_, sys_id, comp_id);
    return n > 0 && emit(buf, n);
  }

  /**
   * send_system() with a raw tail after the fixed fields (Ping, Pong, LinkTestData, RpcRequest,
   * RpcResponse). The frame is built on the stack in a buffer with room for the largest tail
   * the profile can carry for T (system_frames::tail_room).
   */
  template <FramedMessage T>
  bool send_system(const T& msg, const uint8_t* tail, size_t tail_size) {
    uint8_t buf[Config::overhead + 1 + T::MAX_SIZE + system_frames::tail_room<Config>(T::MAX_SIZE)];
    size_t n = system_frames::encode<Config>(buf, sizeof(buf), msg, tail, tail_size, tx_seq_, sys_id, comp_id);
    return n > 0 && emit(buf, n);
  }

  /** The sequence number the node's next frame takes. */
  uint8_t tx_seq() const { return tx_seq_; }

  /**
   * Write a frame the caller encoded itself with tx_seq() and this node's ids (e.g. through
   * another encoder). Like send(): on success the sequence advances and the tx counters count
   * it; returns false when write would block.
   */
  bool send_frame(const uint8_t* frame, size_t len) { return emit(frame, len); }

  // -- receive --------------------------------------------------------------------------

  /**
   * Process received bytes. Every application frame they complete is passed to
   * on_app(const FrameMsgInfo&) (its data is valid until on_app returns); system messages go
   * to the node's services.
   */
  template <typename OnApp>
  void feed(const uint8_t* data, size_t len, uint32_t now_ms, OnApp&& on_app) {
    feed_frames(data, len, now_ms, [&on_app](const FrameMsgInfo& frame) {
      if (frame.valid) on_app(frame);
    });
  }

  /**
   * feed() that also passes on_frame the complete frames the reader skips as invalid (CRC
   * failures: valid == false, frame_size > 0), for callers that report them (the C++ SDK's
   * frame-info subscribers). Valid system messages still go only to the node's services.
   */
  template <typename OnFrame>
  void feed_frames(const uint8_t* data, size_t len, uint32_t now_ms, OnFrame&& on_frame) {
    rx_bytes_ += len;
    reader_.add_data(data, len);
    FrameMsgInfo frame;
    while (reader_.try_next(frame)) {
      if (!frame.valid) {
        on_frame(static_cast<const FrameMsgInfo&>(frame));
        continue;
      }
      rx_frames_++;
      if (frame.is_system) {
        on_system(frame, now_ms);
      } else {
        on_frame(static_cast<const FrameMsgInfo&>(frame));
      }
    }
  }

  /** feed() for a node that receives no application frames (they are dropped). */
  void feed(const uint8_t* data, size_t len, uint32_t now_ms) {
    feed(data, len, now_ms, [](const FrameMsgInfo&) {});
  }

  // -- timers ---------------------------------------------------------------------------

  /** Run the node's timers: peer timeouts, then the heartbeat. */
  void poll(uint32_t now_ms) {
    const int64_t k = heartbeat.timeout_factor;
    for (size_t i = 0; i < peer_count_; i++) {
      Peer& peer = peers_[i];
      if (peer.up && peer.interval_ms && u32_diff(now_ms, peer.last_ms) > k * peer.interval_ms) {
        peer.up = false;
        if (callbacks.on_peer_down) callbacks.on_peer_down(callbacks.ctx, peer);
      }
    }
    if (!heartbeat.enabled) return;
    if (!started_) {
      started_ = true;
      start_ms_ = now_ms;
      hb_next_ = now_ms;
    }
    const int32_t late = u32_diff(now_ms, hb_next_);
    if (late < 0) return;
    send_heartbeat(now_ms);
    if (late >= static_cast<int32_t>(heartbeat.interval_ms)) {
      hb_next_ = now_ms + heartbeat.interval_ms;  // no burst catch-up
    } else {
      hb_next_ += heartbeat.interval_ms;
    }
  }

  // -- state ----------------------------------------------------------------------------

  /** The node's link counters as a LinkStats message. */
  sf_system::LinkStats link_stats() const {
    const ParserDiagnostics d = reader_.diagnostics();
    sf_system::LinkStats s{};
    s.rx_bytes = rx_bytes_;
    s.tx_bytes = tx_bytes_;
    s.rx_frames = rx_frames_;
    s.tx_frames = tx_frames_;
    s.crc_failures = d.cnt_crc_failures;
    s.sync_recoveries = d.cnt_sync_recoveries;
    s.seq_gaps = d.cnt_seq_gaps;
    s.len_errors = d.cnt_len_errors;
    return s;
  }

  /** Reader diagnostics plus rx/tx and dropped-peer counters (a snapshot). */
  NodeDiagnostics diagnostics() const {
    NodeDiagnostics d;
    static_cast<ParserDiagnostics&>(d) = reader_.diagnostics();
    d.rx_bytes = rx_bytes_;
    d.rx_frames = rx_frames_;
    d.tx_bytes = tx_bytes_;
    d.tx_frames = tx_frames_;
    d.peers_dropped = peers_dropped_;
    return d;
  }

  /** The peer table, in the order the peers were first heard. */
  const Peer* peers() const { return peers_; }
  size_t peer_count() const { return peer_count_; }

  /** The peer (sys, comp), or nullptr when it is not in the table. */
  const Peer* find_peer(uint8_t sys, uint8_t comp) const {
    for (size_t i = 0; i < peer_count_; i++) {
      if (peers_[i].sys_id == sys && peers_[i].comp_id == comp) return &peers_[i];
    }
    return nullptr;
  }

  /** The node's frame reader (diagnostics, reset). */
  const Reader& reader() const { return reader_; }
  Reader& reader() { return reader_; }

 private:
  bool emit(const uint8_t* frame, size_t len) {
    if (!callbacks.write || !callbacks.write(callbacks.ctx, frame, len)) return false;
    tx_seq_ = static_cast<uint8_t>(tx_seq_ + 1);
    tx_frames_++;
    tx_bytes_ += len;
    return true;
  }

  Peer* find(uint8_t sys, uint8_t comp) { return const_cast<Peer*>(find_peer(sys, comp)); }

  bool mismatch(uint32_t their_hash) const {
    return wire_hash != 0 && their_hash != 0 && their_hash != wire_hash;
  }

  void on_system(const FrameMsgInfo& frame, uint32_t now_ms) {
    switch (frame.msg_id) {
      case sf_system::Heartbeat::MSG_ID: {
        sf_system::Heartbeat hb;
        hb.deserialize(frame);
        on_heartbeat(frame.system_id, frame.component_id, hb, now_ms);
        return;
      }
      case sf_system::LinkStats::MSG_ID: {
        Peer* peer = find(frame.system_id, frame.component_id);
        if (peer == nullptr) return;
        peer->last_link_stats.deserialize(frame);
        peer->has_link_stats = true;
        if (callbacks.on_link_stats) callbacks.on_link_stats(callbacks.ctx, *peer, peer->last_link_stats);
        return;
      }
      // Services (Ping, RPC, link test) add their SYS_MSG_IDs here.
      default:
        if (callbacks.on_system) callbacks.on_system(callbacks.ctx, frame, now_ms);
        return;
    }
  }

  void on_heartbeat(uint8_t sys, uint8_t comp, const sf_system::Heartbeat& hb, uint32_t now_ms) {
    Peer* peer = find(sys, comp);
    if (peer == nullptr) {
      const size_t limit = max_peers < MaxPeers ? max_peers : MaxPeers;
      if (peer_count_ >= limit) {
        peers_dropped_++;
        return;
      }
      peer = &peers_[peer_count_++];
      *peer = Peer{};
      peer->sys_id = sys;
      peer->comp_id = comp;
      record(*peer, hb, now_ms);
      peer->up = true;
      if (callbacks.on_peer_up) callbacks.on_peer_up(callbacks.ctx, *peer);
      if (mismatch(hb.wire_hash) && callbacks.on_schema_mismatch)
        callbacks.on_schema_mismatch(callbacks.ctx, *peer, hb.wire_hash);
      return;
    }
    const int32_t dc = u32_diff(hb.counter, peer->counter);
    const bool restart = dc < 0 || u32_diff(hb.uptime_ms, peer->uptime_ms) < 0;
    if (!restart && peer->up && dc > 1) peer->lost += static_cast<uint32_t>(dc - 1);
    const uint8_t old_state = peer->state;
    const uint32_t old_hash = peer->wire_hash;
    record(*peer, hb, now_ms);
    if (restart && callbacks.on_restart) callbacks.on_restart(callbacks.ctx, *peer);
    if (peer->state != old_state && callbacks.on_state_change)
      callbacks.on_state_change(callbacks.ctx, *peer, old_state);
    if (hb.wire_hash != old_hash && mismatch(hb.wire_hash) && callbacks.on_schema_mismatch)
      callbacks.on_schema_mismatch(callbacks.ctx, *peer, hb.wire_hash);
    if (!peer->up) {
      peer->up = true;
      if (callbacks.on_peer_up) callbacks.on_peer_up(callbacks.ctx, *peer);
    }
  }

  static void record(Peer& peer, const sf_system::Heartbeat& hb, uint32_t now_ms) {
    peer.last_ms = now_ms;
    peer.counter = hb.counter;
    peer.uptime_ms = hb.uptime_ms;
    peer.interval_ms = hb.interval_ms;
    peer.state = hb.state;
    peer.wire_hash = hb.wire_hash;
    peer.node_type = hb.node_type;
    peer.flags = hb.flags;
    peer.protocol_version = hb.protocol_version;
  }

  void send_heartbeat(uint32_t now_ms) {
    const uint32_t counter = hb_counter_++;  // a skipped heartbeat still uses its number
    sf_system::Heartbeat hb{};
    hb.uptime_ms = now_ms - start_ms_;
    hb.counter = counter;
    hb.wire_hash = wire_hash;
    hb.interval_ms = heartbeat.interval_ms;
    hb.protocol_version = sf_system::PROTOCOL_VERSION;
    hb.node_type = heartbeat.node_type;
    hb.state = static_cast<uint8_t>(state);
    hb.flags = capabilities();
    send_system(hb);
    if (heartbeat.stats_every > 0 && counter % heartbeat.stats_every == 0) send_system(link_stats());
  }

  Reader reader_;
  Peer peers_[MaxPeers]{};
  size_t peer_count_ = 0;
  uint8_t tx_seq_ = 0;
  uint32_t tx_frames_ = 0;
  uint64_t tx_bytes_ = 0;
  uint32_t rx_frames_ = 0;
  uint64_t rx_bytes_ = 0;
  uint32_t peers_dropped_ = 0;
  bool started_ = false;
  uint32_t start_ms_ = 0;
  uint32_t hb_counter_ = 0;
  uint32_t hb_next_ = 0;
};

}  // namespace structframe
