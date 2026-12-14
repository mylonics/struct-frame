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
 * System-message dispatch (on_system below): Heartbeat and LinkStats always go to the node's
 * heartbeat service. Every other SYS_MSG_ID goes to the handler registered for it
 * (register_handler; one handler per id, a later registration replaces an earlier one, as in
 * Python's SystemNode.register), else a Ping to the built-in responder (respond_to_ping, on by
 * default; it answers with a Pong and reads no clock), else to callbacks.on_system. So the
 * services (LatencyProbe in sf_latency.hpp, LinkTestResponder / LinkTestRunner in
 * sf_link_test.hpp) and the application's own handlers share one table: the application keeps
 * the ids no service claims (vendor ids 0xF0-0xFF, RPC, ...) through register_handler or
 * on_system, and may take over an id (e.g. Ping) by registering its own handler. A responder
 * and a runner on the same node both claim LinkTestData; the one created last receives it.
 * Services also add a timer callback (add_poller) that poll() runs after the heartbeat. Both
 * tables are fixed arrays (SF_NODE_MAX_HANDLERS, SF_NODE_MAX_POLLERS); services remove their
 * entries when they are destroyed.
 *
 * The node needs the system-frame support: it does not compile with SF_DISABLE_SYSTEM_FRAMES.
 */

#pragma once

#include <cstddef>
#include <cstdint>
#include <initializer_list>
#include <string_view>

#include "frame_profiles.hpp"
#include "sf_system.structframe.hpp"

#if !SF_SYSTEM_FRAMES_ENABLED
#error "sf_node.hpp needs system frames (heartbeats are system messages): do not define SF_DISABLE_SYSTEM_FRAMES"
#endif

/* Handlers of system messages a node can hold (register_handler). The services use up to 7:
 * LatencyProbe 1, LinkTestResponder 3, LinkTestRunner 3. */
#ifndef SF_NODE_MAX_HANDLERS
#define SF_NODE_MAX_HANDLERS 8
#endif
/* Timer callbacks a node can hold (add_poller); LinkTestResponder and LinkTestRunner use one each. */
#ifndef SF_NODE_MAX_POLLERS
#define SF_NODE_MAX_POLLERS 4
#endif
static_assert(SF_NODE_MAX_HANDLERS >= 1 && SF_NODE_MAX_POLLERS >= 1, "node tables need at least one entry");

namespace structframe {

/** Signed a - b of two u32 values (times or counters that may have wrapped). */
constexpr int32_t u32_diff(uint32_t a, uint32_t b) { return static_cast<int32_t>(a - b); }

/** A package for combine_wire_hashes: its id (0 when it has none), name and WIRE_HASH. */
struct WirePackage {
  uint8_t package_id;
  std::string_view name;
  uint32_t wire_hash;
};

constexpr bool wire_package_before(const WirePackage& a, const WirePackage& b) {
  return a.package_id != b.package_id ? a.package_id < b.package_id : a.name < b.name;
}

/** The wire hash of several packages together, for a node whose schema spans them: FNV-1a-32
 *  over each package's WIRE_HASH as a little-endian u32, in order of package id and then name;
 *  one package's combined hash is its own. The umbrella header's structframe::WIRE_HASH is
 *  this value over every package generated with it. List each package once. */
constexpr uint32_t combine_wire_hashes(const WirePackage* packages, size_t count) {
  if (count == 1) return packages[0].wire_hash;
  // Indices, not pointers: GCC cannot constant-evaluate comparing a pointer into an
  // initializer_list's array with null. `count` stands for "none".
  uint32_t h = 0x811C9DC5u;
  size_t prev = count;
  for (size_t taken = 0; taken < count; taken++) {
    size_t next = count;  // the first package after prev
    for (size_t i = 0; i < count; i++) {
      if (prev != count && !wire_package_before(packages[prev], packages[i])) continue;
      if (next == count || wire_package_before(packages[i], packages[next])) next = i;
    }
    if (next == count) break;
    for (unsigned b = 0; b < 4; b++) {
      h ^= static_cast<uint8_t>(packages[next].wire_hash >> (8u * b));
      h *= 0x01000193u;
    }
    prev = next;
  }
  return h;
}

constexpr uint32_t combine_wire_hashes(std::initializer_list<WirePackage> packages) {
  return combine_wire_hashes(packages.begin(), packages.size());
}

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

/**
 * Handler of one system message (register_handler): the frame (decode its fixed fields with
 * msg.deserialize(frame)), its raw tail and the time given to feed(). The frame is valid until
 * the handler returns.
 */
using SystemHandlerFn = void (*)(void* ctx, const FrameMsgInfo& frame, const uint8_t* tail, size_t tail_size,
                                 uint32_t now_ms);
/** A timer callback (add_poller), run by every poll() after the heartbeat. */
using PollerFn = void (*)(void* ctx, uint32_t now_ms);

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
  using config_type = Config;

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
  /** The built-in Ping responder (conformance 9.6); it reads no clock. */
  bool respond_to_ping = true;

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
    for (size_t i = 0; i < handler_count_; i++) caps |= handlers_[i].capability;
    return caps;
  }

  /** True when a message for (target_sys, target_comp) is for this node; 0 is a wildcard. */
  bool addressed_to_me(uint8_t target_sys, uint8_t target_comp) const {
    return (target_sys == 0 || target_sys == sys_id) && (target_comp == 0 || target_comp == comp_id);
  }

  /**
   * Route system message sys_msg_id to fn(ctx, frame, tail, tail_size, now_ms), replacing an
   * earlier handler of that id; capability is added to the heartbeat flags. Returns false for
   * Heartbeat and LinkStats (the node handles them) and when SF_NODE_MAX_HANDLERS are in use.
   */
  bool register_handler(uint8_t sys_msg_id, SystemHandlerFn fn, void* ctx, uint8_t capability = 0) {
    if (fn == nullptr || sys_msg_id == sf_system::Heartbeat::MSG_ID || sys_msg_id == sf_system::LinkStats::MSG_ID)
      return false;
    size_t i = 0;
    while (i < handler_count_ && handlers_[i].sys_msg_id != sys_msg_id) i++;
    if (i == handler_count_) {
      if (handler_count_ >= SF_NODE_MAX_HANDLERS) return false;
      handler_count_++;
    }
    handlers_[i] = Handler{sys_msg_id, capability, fn, ctx};
    return true;
  }

  /** Remove the handler of sys_msg_id if it is still the one registered with ctx. */
  void unregister_handler(uint8_t sys_msg_id, void* ctx) {
    for (size_t i = 0; i < handler_count_; i++) {
      if (handlers_[i].sys_msg_id == sys_msg_id && handlers_[i].ctx == ctx) {
        for (size_t j = i + 1; j < handler_count_; j++) handlers_[j - 1] = handlers_[j];
        handler_count_--;
        return;
      }
    }
  }

  /** Call fn(ctx, now_ms) from every poll(), after the heartbeat, in the order added. False
   * when SF_NODE_MAX_POLLERS are in use. */
  bool add_poller(PollerFn fn, void* ctx) {
    if (fn == nullptr || poller_count_ >= SF_NODE_MAX_POLLERS) return false;
    pollers_[poller_count_++] = Poller{fn, ctx};
    return true;
  }

  /** Remove a poller added with (fn, ctx). */
  void remove_poller(PollerFn fn, void* ctx) {
    for (size_t i = 0; i < poller_count_; i++) {
      if (pollers_[i].fn == fn && pollers_[i].ctx == ctx) {
        for (size_t j = i + 1; j < poller_count_; j++) pollers_[j - 1] = pollers_[j];
        poller_count_--;
        return;
      }
    }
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

  /** Run the node's timers: peer timeouts, then the heartbeat, then the services' pollers. */
  void poll(uint32_t now_ms) {
    const int64_t k = heartbeat.timeout_factor;
    for (size_t i = 0; i < peer_count_; i++) {
      Peer& peer = peers_[i];
      if (peer.up && peer.interval_ms && u32_diff(now_ms, peer.last_ms) > k * peer.interval_ms) {
        peer.up = false;
        if (callbacks.on_peer_down) callbacks.on_peer_down(callbacks.ctx, peer);
      }
    }
    poll_heartbeat(now_ms);
    for (size_t i = 0; i < poller_count_; i++) pollers_[i].fn(pollers_[i].ctx, now_ms);
  }

 private:
  void poll_heartbeat(uint32_t now_ms) {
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

 public:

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
      default:
        break;
    }
    for (size_t i = 0; i < handler_count_; i++) {
      if (handlers_[i].sys_msg_id == frame.msg_id) {
        size_t tail_size = 0;
        const uint8_t* tail = system_frames::tail(frame, tail_size);
        handlers_[i].fn(handlers_[i].ctx, frame, tail, tail_size, now_ms);
        return;
      }
    }
    if (frame.msg_id == sf_system::Ping::MSG_ID && respond_to_ping) {
      answer_ping(frame);
      return;
    }
    if (callbacks.on_system) callbacks.on_system(callbacks.ctx, frame, now_ms);
  }

  /* Answer a Ping for this node with a Pong echoing its time, sequence and padding (an empty
   * tail when the padding does not fit this profile's Pong). */
  void answer_ping(const FrameMsgInfo& frame) {
    sf_system::Ping ping;
    ping.deserialize(frame);
    if (!addressed_to_me(ping.target_sys, ping.target_comp)) return;
    size_t tail_size = 0;
    const uint8_t* tail = system_frames::tail(frame, tail_size);
    const size_t limit = system_frames::tail_limit<Config>(sf_system::Pong::MSG_ID);
    sf_system::Pong pong{};
    pong.t_send_us = ping.t_send_us;
    pong.seq = ping.seq;
    pong.max_tail = static_cast<uint16_t>(limit);
    if (tail_size > limit) tail_size = 0;
    send_system(pong, tail_size ? tail : nullptr, tail_size);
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

  struct Handler {
    uint8_t sys_msg_id;
    uint8_t capability;
    SystemHandlerFn fn;
    void* ctx;
  };
  struct Poller {
    PollerFn fn;
    void* ctx;
  };

  Reader reader_;
  Handler handlers_[SF_NODE_MAX_HANDLERS]{};
  size_t handler_count_ = 0;
  Poller pollers_[SF_NODE_MAX_POLLERS]{};
  size_t poller_count_ = 0;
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
