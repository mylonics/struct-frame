// Struct Frame SDK Client for C++
// Header-only, zero heap allocation, zero virtual dispatch implementation.
//
// All internal state is preallocated. Incoming bytes are automatically
// parsed (by an AccumulatingReader: frames split across reads, resync and
// diagnostics behave as in every other runtime) and dispatched to registered
// subscribers with no dynamic memory use. The frame profile Config and
// message-info callback are compile-time template parameters — all
// parse/encode calls are fully inlined with no vtable overhead.
//
// Optionally (NodeMaxPeers > 0) the SDK owns a SystemNode (sf_node.hpp): system
// messages such as heartbeats go to the node before any application dispatch,
// and application frames share the node's transmit sequence.

#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <new>
#include <type_traits>
#include <utility>

// Parser/encoder infrastructure (FrameMsgInfo, MessageInfo, FrameEncoder*).
// Included here so the SDK umbrella headers are self-contained.
#include "../frame_profiles.hpp"
#ifndef SF_DISABLE_SYSTEM_FRAMES
#include "../sf_node.hpp"
#endif
#include "transport.hpp"

namespace structframe {
struct MessageInfo;

namespace sdk {

// ============================================================================
// IStructFrameSdk — non-template base used by SubscriptionHandle
// ============================================================================

class IStructFrameSdk {
 public:
  virtual ~IStructFrameSdk() = default;
  virtual void FreeSlot(size_t idx) = 0;
};

// ============================================================================
// SubscriptionHandle — RAII, move-only subscription token
// ============================================================================

/**
 * Returned by StructFrameSdk::subscribe(). Auto-unsubscribes on destruction.
 * Must be kept alive (as a class member or named local) for as long as the
 * subscription is needed.
 *
 * Discarding without assigning to a named variable immediately unsubscribes —
 * mark the return type [[nodiscard]] at call site to catch this mistake at
 * compile time. The class itself is [[nodiscard]] to trigger a warning.
 */
class [[nodiscard]] SubscriptionHandle {
 public:
  static constexpr size_t INVALID = ~size_t{0};

  SubscriptionHandle() : sdk_(nullptr), slot_idx_(INVALID) {}
  SubscriptionHandle(IStructFrameSdk* sdk, size_t idx) : sdk_(sdk), slot_idx_(idx) {}

  ~SubscriptionHandle() { Unsubscribe(); }

  SubscriptionHandle(SubscriptionHandle&& other) noexcept : sdk_(other.sdk_), slot_idx_(other.slot_idx_) {
    other.sdk_ = nullptr;
    other.slot_idx_ = INVALID;
  }

  SubscriptionHandle& operator=(SubscriptionHandle&& other) noexcept {
    if (this != &other) {
      Unsubscribe();
      sdk_ = other.sdk_;
      slot_idx_ = other.slot_idx_;
      other.sdk_ = nullptr;
      other.slot_idx_ = INVALID;
    }
    return *this;
  }

  SubscriptionHandle(const SubscriptionHandle&) = delete;
  SubscriptionHandle& operator=(const SubscriptionHandle&) = delete;

  void Unsubscribe() {
    if (sdk_ != nullptr && slot_idx_ != INVALID) {
      sdk_->FreeSlot(slot_idx_);
      sdk_ = nullptr;
      slot_idx_ = INVALID;
    }
  }

  bool IsActive() const { return sdk_ != nullptr && slot_idx_ != INVALID; }

 private:
  IStructFrameSdk* sdk_;
  size_t slot_idx_;
};

// ============================================================================
// StructFrameSdkConfigT
// ============================================================================

template <typename TransportT>
struct StructFrameSdkConfigT {
  TransportT* transport = nullptr;
};

#ifndef SF_DISABLE_SYSTEM_FRAMES
/**
 * Settings of the SystemNode an SDK owns (StructFrameSdkT with NodeMaxPeers > 0).
 * Heartbeat sending is off unless heartbeat.enabled.
 */
struct SdkNodeConfig {
  uint8_t sys_id = 0;
  uint8_t comp_id = 0;
  uint32_t wire_hash = 0;  // your schema's WIRE_HASH (0 = unknown)
  structframe::HeartbeatConfig heartbeat{};
};
#endif

enum class SendError : uint8_t {
  None = 0,
  NoTransport,   ///< transport_ is null
  EncodeFailed,  ///< frame did not fit in MaxFrameSize (or encode returned 0)
  PartialWrite,  ///< transport wrote fewer bytes than the encoded frame
};

struct [[nodiscard]] SendResult {
  bool success = false;
  size_t attempted_bytes = 0;
  size_t bytes_written = 0;
  SendError error = SendError::None;

  explicit operator bool() const { return success; }
};

// ============================================================================
// StructFrameSdkT — main SDK (zero heap, zero virtual dispatch, auto-dispatch)
// ============================================================================

/**
 * Struct Frame SDK client.
 *
 * All internal state is stack/member allocated — no dynamic memory.
 * Incoming bytes from the transport are automatically parsed and dispatched
 * to all matching subscribers without any explicit user action.
 *
 * The frame profile Config is a compile-time template parameter, so all
 * parse/encode calls are fully inlined with zero virtual dispatch overhead.
 *
 * Template parameters (adjust for your platform):
 *   Config           — frame profile configuration (e.g., ProfileStandardConfig)
 *   MaxBuffer        — reader buffer for a frame split across Feed() calls (default 8192)
 *   MaxSubscriptions — maximum concurrent subscriptions               (default 32)
 *   MaxFrameSize     — maximum outgoing frame size in bytes            (default 512)
 *   MaxCallableSize  — max size of a captured lambda/functor           (default 64)
 *                      Exceeding this causes a compile-time error.
 *   TransportT       — concrete transport type used by this SDK instance
 *   NodeMaxPeers     — 0 (default): no node. > 0: the SDK owns a SystemNode with
 *                      a peer table of this size (see Node(), Poll()).
 *
 * Usage:
 *   // Concrete transport type selected at compile time:
 *   StructFrameSdkT<ProfileSensorConfig, 2048, 8, 256, 32, MyTransport>
 *       sdk(&transport, &get_msg_info);
 *
 * Thread safety:
 *   This class is NOT thread-safe. All methods — including Feed(), Send(),
 *   subscribe(), and subscribeFrameInfo() — must be called from a single
 *   thread or protected by an external mutex.
 *
 *   The transport data callback (registered in the constructor) calls Feed()
 *   on whatever thread the transport fires it. If that is a different thread
 *   from the one calling Send() or subscribe(), external synchronisation is
 *   required.
 *
 *   With a node, Poll() (the node's timers) must be called on the same thread
 *   as Feed()/Send(), or under the same external mutex.
 *
 *   Subscribe/unsubscribe IS reentrant with respect to dispatch: it is safe
 *   to call subscribe() or let a SubscriptionHandle go out of scope inside a
 *   subscriber callback, because the slot array is never compacted during
 *   dispatch.
 */
template <typename Config, size_t MaxBuffer = 8192, size_t MaxSubscriptions = 32, size_t MaxFrameSize = 512,
          size_t MaxCallableSize = 64, typename TransportT = BaseTransport, size_t NodeMaxPeers = 0>
class StructFrameSdkT : public IStructFrameSdk {
 public:
  using MessageInfoFn = structframe::MessageInfo (*)(uint16_t);
  /** The frame reader (also the node's reader when the SDK owns a node). */
  using Reader = structframe::AccumulatingReader<Config, MaxBuffer, MessageInfoFn>;
  /** True when the SDK owns a SystemNode. */
  static constexpr bool kHasNode = NodeMaxPeers > 0;
#ifndef SF_DISABLE_SYSTEM_FRAMES
  using NodeType = structframe::SystemNode<Config, (NodeMaxPeers > 0 ? NodeMaxPeers : 1), MaxBuffer, MessageInfoFn>;
  using RxType = std::conditional_t<kHasNode, NodeType, Reader>;
#else
  static_assert(!kHasNode, "The SDK's SystemNode needs system frames (SF_DISABLE_SYSTEM_FRAMES is defined)");
  using RxType = Reader;
#endif

  // Non-copyable, non-movable: internal buffer addresses must remain stable.
  StructFrameSdkT(const StructFrameSdkT&) = delete;
  StructFrameSdkT& operator=(const StructFrameSdkT&) = delete;
  StructFrameSdkT(StructFrameSdkT&&) = delete;
  StructFrameSdkT& operator=(StructFrameSdkT&&) = delete;

  /**
   * Construct the SDK with a transport and message-info callback.
   *
   * @param transport  Transport for sending/receiving data (may be nullptr for feed-only use)
   * @param get_message_info  Callable: MessageInfo(uint16_t msg_id) — returns
   *                          size/magic info for a given message ID
   */
  StructFrameSdkT(TransportT* transport, MessageInfoFn get_message_info)
      : transport_(transport), get_message_info_(get_message_info), rx_(MakeRx(get_message_info)) {
    for (size_t i = 0; i < MaxSubscriptions; ++i) {
      slots_[i].active = false;
    }
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if constexpr (kHasNode) {
      // The node writes through this SDK's transport and reports to SetNodeEvents()'s callbacks.
      structframe::NodeCallbacks cb;
      cb.ctx = this;
      cb.write = &StructFrameSdkT::NodeWrite;
      cb.on_peer_up = [](void* c, const Peer& p) {
        auto& e = static_cast<StructFrameSdkT*>(c)->node_events_;
        if (e.on_peer_up) e.on_peer_up(e.ctx, p);
      };
      cb.on_peer_down = [](void* c, const Peer& p) {
        auto& e = static_cast<StructFrameSdkT*>(c)->node_events_;
        if (e.on_peer_down) e.on_peer_down(e.ctx, p);
      };
      cb.on_restart = [](void* c, const Peer& p) {
        auto& e = static_cast<StructFrameSdkT*>(c)->node_events_;
        if (e.on_restart) e.on_restart(e.ctx, p);
      };
      cb.on_state_change = [](void* c, const Peer& p, uint8_t old_state) {
        auto& e = static_cast<StructFrameSdkT*>(c)->node_events_;
        if (e.on_state_change) e.on_state_change(e.ctx, p, old_state);
      };
      cb.on_schema_mismatch = [](void* c, const Peer& p, uint32_t their_hash) {
        auto& e = static_cast<StructFrameSdkT*>(c)->node_events_;
        if (e.on_schema_mismatch) e.on_schema_mismatch(e.ctx, p, their_hash);
      };
      cb.on_link_stats = [](void* c, const Peer& p, const sf_system::LinkStats& stats) {
        auto& e = static_cast<StructFrameSdkT*>(c)->node_events_;
        if (e.on_link_stats) e.on_link_stats(e.ctx, p, stats);
      };
      cb.on_system = [](void* c, const FrameMsgInfo& frame, uint32_t now_ms) {
        auto& e = static_cast<StructFrameSdkT*>(c)->node_events_;
        if (e.on_system) e.on_system(e.ctx, frame, now_ms);
      };
      rx_.callbacks = cb;
    }
#endif
    if (transport_ != nullptr) {
      transport_->OnData(&StructFrameSdkT::DataCallbackWrapper, this);
      transport_->OnError(&StructFrameSdkT::ErrorCallbackWrapper, this);
      transport_->OnClose(&StructFrameSdkT::CloseCallbackWrapper, this);
    }
  }

  /**
  * Construct with a StructFrameSdkConfigT (transport only; get_message_info still required).
   */
  StructFrameSdkT(const StructFrameSdkConfigT<TransportT>& config, MessageInfoFn get_message_info)
      : StructFrameSdkT(config.transport, get_message_info) {}

#ifndef SF_DISABLE_SYSTEM_FRAMES
  /**
   * Construct an SDK that owns a SystemNode (NodeMaxPeers > 0) with the given identity and
   * heartbeat settings. Drive its timers with Poll(now_ms).
   */
  StructFrameSdkT(TransportT* transport, MessageInfoFn get_message_info, const SdkNodeConfig& node)
    requires kHasNode
      : StructFrameSdkT(transport, get_message_info) {
    rx_.sys_id = node.sys_id;
    rx_.comp_id = node.comp_id;
    rx_.wire_hash = node.wire_hash;
    rx_.heartbeat = node.heartbeat;
  }
#endif

  ~StructFrameSdkT() {
    // Unregister transport callbacks first so the transport cannot call
    // into a partially-destroyed object after this destructor returns.
    if (transport_ != nullptr) {
      transport_->OnData(nullptr, nullptr);
      transport_->OnError(nullptr, nullptr);
      transport_->OnClose(nullptr, nullptr);
    }
    for (size_t i = 0; i < MaxSubscriptions; ++i) {
      DestroySlot(i);
    }
  }

  // -----------------------------------------------------------------------
  // Transport lifecycle
  // -----------------------------------------------------------------------

  void Connect() {
    if (transport_ != nullptr) transport_->Connect();
  }

  void Disconnect() {
    if (transport_ != nullptr) transport_->Disconnect();
  }

  bool IsConnected() const { return transport_ != nullptr && transport_->IsConnected(); }

  // -----------------------------------------------------------------------
  // Subscribe
  // -----------------------------------------------------------------------

  /**
   * Subscribe to messages of type TMessage identified by msgId.
   *
   * The callback is stored inline inside the SDK — no heap allocation.
   * Callback signature: void(const TMessage&, uint16_t msgId)
   *
   * Returns a SubscriptionHandle (RAII). Keep it alive as long as the
   * subscription is needed; destroying it auto-unsubscribes.
   *
   * Lambdas that capture more than MaxCallableSize bytes trigger a
   * static_assert at compile time.
   */
  template <typename TMessage, typename Callable>
  [[nodiscard]] SubscriptionHandle subscribe(uint16_t msgId, Callable&& callback) {
    static_assert(sizeof(Callable) <= MaxCallableSize,
                  "Captured lambda/functor exceeds MaxCallableSize. "
                  "Reduce captures or increase MaxCallableSize template parameter.");
    static_assert(alignof(Callable) <= alignof(std::max_align_t),
                  "Callable alignment requirement exceeds max_align_t.");

    const size_t idx = FindFreeSlot();
    if (idx == SubscriptionHandle::INVALID) {
      return SubscriptionHandle();  // all slots full
    }

    Slot& slot = slots_[idx];
    slot.active = true;
    slot.msg_id = msgId;

    // Placement-construct the callable into the inline storage.
    new (slot.callable_storage) Callable(std::forward<Callable>(callback));

    slot.dispatch_bytes = [](const uint8_t* payload, size_t len, uint16_t id, void* ctx) {
      TMessage msg{};
      msg.deserialize(payload, len);
      (*static_cast<Callable*>(ctx))(msg, id);
    };

    slot.dispatch_typed = [](const void* msg, uint16_t id, void* ctx) {
      (*static_cast<Callable*>(ctx))(*static_cast<const TMessage*>(msg), id);
    };

    slot.destroy_fn = [](void* ctx) { static_cast<Callable*>(ctx)->~Callable(); };

    return SubscriptionHandle(this, idx);
  }

  /**
   * Subscribe with a plain function pointer (no capture needed).
   */
  template <typename TMessage>
  [[nodiscard]] SubscriptionHandle subscribe(uint16_t msgId, void (*callback)(const TMessage&, uint16_t)) {
    return subscribe<TMessage>(msgId, [callback](const TMessage& msg, uint16_t id) { callback(msg, id); });
  }

  /**
   * Subscribe to every complete frame as raw FrameMsgInfo.
   *
   * Callback signature: void(const FrameMsgInfo&)
   */
  template <typename Callable>
  [[nodiscard]] SubscriptionHandle subscribeFrameInfo(Callable&& callback) {
    static_assert(sizeof(Callable) <= MaxCallableSize,
                  "Captured lambda/functor exceeds MaxCallableSize. "
                  "Reduce captures or increase MaxCallableSize template parameter.");
    static_assert(alignof(Callable) <= alignof(std::max_align_t),
                  "Callable alignment requirement exceeds max_align_t.");

    const size_t idx = FindFreeSlot();
    if (idx == SubscriptionHandle::INVALID) {
      return SubscriptionHandle();
    }

    Slot& slot = slots_[idx];
    slot.active = true;
    slot.msg_id = 0;
    slot.match_all = true;

    new (slot.callable_storage) Callable(std::forward<Callable>(callback));

    slot.dispatch_bytes = nullptr;
    slot.dispatch_typed = nullptr;
    slot.dispatch_frame_info = [](const FrameMsgInfo& frame, void* ctx) { (*static_cast<Callable*>(ctx))(frame); };

    slot.destroy_fn = [](void* ctx) { static_cast<Callable*>(ctx)->~Callable(); };

    return SubscriptionHandle(this, idx);
  }

  // -----------------------------------------------------------------------
  // Notify (direct dispatch, bypasses transport/parser)
  // -----------------------------------------------------------------------

  /**
   * Directly dispatch a pre-deserialized message to all matching subscribers.
   * Useful for injecting messages in tests or for internally generated events.
   */
  template <typename TMessage>
  void NotifyObservers(uint16_t msgId, const TMessage& message) {
    for (size_t i = 0; i < MaxSubscriptions; ++i) {
      Slot& slot = slots_[i];
      if (slot.active && slot.msg_id == msgId && slot.dispatch_typed != nullptr) {
        slot.dispatch_typed(&message, msgId, slot.callable_storage);
      }
    }
  }

  // -----------------------------------------------------------------------
  // Feed (explicit parse trigger)
  // -----------------------------------------------------------------------

  /**
   * Feed raw bytes into the receive buffer and parse/dispatch any complete
   * frames. Called automatically via the transport data callback; can also
   * be called directly for testing or non-transport use.
   */
  void Feed(const uint8_t* data, size_t length) {
    if (data == nullptr || length == 0) return;
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if constexpr (kHasNode) {
      FeedNode(data, length, clock_fn_ != nullptr ? clock_fn_(clock_ctx_) : last_poll_ms_);
    } else
#endif
    {
      // Every complete frame, valid or not (CRC failures reach frame-info subscribers).
      ReaderRef().add_data(data, length);
      FrameMsgInfo frame;
      while (ReaderRef().try_next(frame)) Dispatch(frame);
    }
  }

#ifndef SF_DISABLE_SYSTEM_FRAMES
  /**
   * Feed() with the time the bytes arrived (an SDK that owns a node; the node records when
   * each peer was last heard). Feed() without a time uses SetClock()'s clock, else the time
   * of the last Poll().
   */
  void Feed(const uint8_t* data, size_t length, uint32_t now_ms)
    requires kHasNode
  {
    if (data == nullptr || length == 0) return;
    FeedNode(data, length, now_ms);
  }
#endif

  template <typename Buffer>
  void Feed(const Buffer& data) {
    Feed(data.data(), data.size());
  }

  // -----------------------------------------------------------------------
  // Send
  // -----------------------------------------------------------------------

  /**
   * Serialize and send a typed message through the transport.
   * Uses FrameEncoderWithCrc or FrameEncoderMinimal based on the profile
   * — fully inlined, no virtual dispatch.
   * Returns verbose send result with attempted and actual bytes written.
   */
  template <typename TMessage>
  SendResult Send(const TMessage& message) {
    // For fixed-size messages the frame size is known at compile time.
    // Nested if constexpr is required because accessing T::IS_VARIABLE directly
    // in a compound expression is a hard error when IS_VARIABLE doesn't exist.
    if constexpr (!IsVariableMessage<TMessage>()) {
      static_assert(Config::overhead + TMessage::MAX_SIZE <= MaxFrameSize,
                    "Encoded frame exceeds MaxFrameSize. "
                    "Increase MaxFrameSize template parameter or reduce the message size.");
    }
    if (transport_ == nullptr) return {false, 0, 0, SendError::NoTransport};
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if constexpr (kHasNode) {
      // The node's next sequence number and identity, shared with its system messages.
      uint8_t frame_buf[MaxFrameSize];
      const size_t framedLen = EncodeMessage(frame_buf, message, rx_.tx_seq(), rx_.sys_id, rx_.comp_id);
      return SendThroughNode(frame_buf, framedLen, SendError::EncodeFailed);
    }
#endif
    return SendWithHeader(message, 0, 0, 0);
  }

  /**
   * Send a typed message with explicit header fields (written on profiles that carry them).
   * These bypass the node, if any: its sequence counter neither supplies nor counts them.
   */
  template <typename TMessage>
  SendResult Send(const TMessage& message, uint8_t seq, uint8_t sys_id = 0, uint8_t comp_id = 0) {
    if constexpr (!IsVariableMessage<TMessage>()) {
      static_assert(Config::overhead + TMessage::MAX_SIZE <= MaxFrameSize,
                    "Encoded frame exceeds MaxFrameSize. "
                    "Increase MaxFrameSize template parameter or reduce the message size.");
    }
    if (transport_ == nullptr) return {false, 0, 0, SendError::NoTransport};
    return SendWithHeader(message, seq, sys_id, comp_id);
  }

  /**
   * Frame and send a pre-serialized payload through the transport.
   * Uses an internal raw-frame encoder — fully inlined, no virtual dispatch.
   * Returns verbose send result with attempted and actual bytes written.
   */
  SendResult SendRaw(uint16_t msgId, const uint8_t* data, size_t dataLen) {
    if (transport_ == nullptr) return {};
    uint8_t frame_buf[MaxFrameSize];
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if constexpr (kHasNode) {
      const size_t len = EncodeRawFrame(msgId, data, dataLen, frame_buf, MaxFrameSize, get_message_info_,
                                        rx_.tx_seq(), rx_.sys_id, rx_.comp_id);
      if (len == 0) return {};
      SendResult r = SendThroughNode(frame_buf, len, SendError::None);
      r.error = SendError::None;
      return r;
    }
#endif
    const size_t framedLen = EncodeRawFrame(msgId, data, dataLen, frame_buf, MaxFrameSize, get_message_info_);
    if (framedLen == 0) return {};
    const size_t written = transport_->Send(frame_buf, framedLen);
    return SendResult{written == framedLen, framedLen, written};
  }

  template <typename Buffer>
  SendResult SendRaw(uint16_t msgId, const Buffer& data) {
    return SendRaw(msgId, data.data(), data.size());
  }

  /**
   * Forward a parsed FrameMsgInfo through this SDK's transport.
   *
   * This is useful when bridging SDK instances with different profiles:
   * subscribeFrameInfo on one side, then Send(frame_info) on the other side.
   */
  SendResult Send(const FrameMsgInfo& frame_info) {
    if (transport_ == nullptr) return {};
    if (!frame_info.valid || frame_info.msg_data == nullptr) return {};
    return SendRaw(frame_info.msg_id, frame_info.msg_data, frame_info.msg_len);
  }

  /**
   * Directly forward a complete frame through this SDK's transport.
   *
   * This bypasses re-encoding and assumes the source and destination use
   * the same frame profile.
   */
  SendResult SendDirect(const FrameMsgInfo& frame_info) {
    if (transport_ == nullptr) return {};
    if (frame_info.frame_data != nullptr && frame_info.frame_size > 0) {
      const size_t written = transport_->Send(frame_info.frame_data, frame_info.frame_size);
      return SendResult{written == frame_info.frame_size, frame_info.frame_size, written};
    }
    return {};
  }

  // -----------------------------------------------------------------------
  // Diagnostics and the node
  // -----------------------------------------------------------------------

  /**
   * Reader diagnostics (CRC failures, resyncs, sequence gaps, system frames, ...); with a node,
   * the node's NodeDiagnostics, which add rx/tx byte and frame counts and dropped peers.
   */
  auto Diagnostics() const {
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if constexpr (kHasNode) return rx_.diagnostics();
    else return rx_.diagnostics();
#else
    return rx_.diagnostics();
#endif
  }

  /**
   * Run the node's timers (peer timeouts, then a heartbeat when one is due): call it
   * regularly, e.g. every few milliseconds, with a u32 millisecond clock. Does nothing for an
   * SDK without a node.
   */
  void Poll(uint32_t now_ms) {
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if constexpr (kHasNode) {
      last_poll_ms_ = now_ms;
      rx_.poll(now_ms);
    }
#endif
    (void)now_ms;
  }

#ifndef SF_DISABLE_SYSTEM_FRAMES
  /**
   * The SystemNode (identity, heartbeat settings, state, peers(), send_system(), ...). Its
   * write callback is this SDK's transport; set events with SetNodeEvents(), not its callbacks.
   */
  NodeType& Node()
    requires kHasNode
  {
    return rx_;
  }
  const NodeType& Node() const
    requires kHasNode
  {
    return rx_;
  }

  /**
   * The node's events (on_peer_up, on_peer_down, on_restart, on_state_change,
   * on_schema_mismatch, on_link_stats, on_system), called with events.ctx. events.write is
   * ignored: the node writes through the SDK's transport.
   */
  void SetNodeEvents(const structframe::NodeCallbacks& events)
    requires kHasNode
  {
    node_events_ = events;
  }

  /**
   * The clock Feed() uses for the node when no time is given (a u32 millisecond count).
   * Without one, Feed() uses the time of the last Poll().
   */
  void SetClock(uint32_t (*fn)(void*), void* ctx = nullptr) {
    clock_fn_ = fn;
    clock_ctx_ = ctx;
  }
#endif

  // -----------------------------------------------------------------------
  // Transport event callbacks
  // -----------------------------------------------------------------------

  /**
   * Register a callback to be invoked when the transport reports an error.
   * Signature: void(const char* message, void* ctx)
   */
  void SetErrorCallback(void (*fn)(const char*, void*), void* ctx = nullptr) {
    error_fn_ = fn;
    error_ctx_ = ctx;
  }

  /**
   * Register a callback to be invoked when the transport closes.
   * Signature: void(void* ctx)
   */
  void SetCloseCallback(void (*fn)(void*), void* ctx = nullptr) {
    close_fn_ = fn;
    close_ctx_ = ctx;
  }

  // IStructFrameSdk
  void FreeSlot(size_t idx) override {
    if (idx < MaxSubscriptions) DestroySlot(idx);
  }

 private:
  struct Slot {
    bool active = false;
    uint16_t msg_id = 0;
    bool match_all = false;
    void (*dispatch_bytes)(const uint8_t* payload, size_t len, uint16_t msgId, void* ctx) = nullptr;
    void (*dispatch_typed)(const void* msg, uint16_t msgId, void* ctx) = nullptr;
    void (*dispatch_frame_info)(const FrameMsgInfo& frame, void* ctx) = nullptr;
    void (*destroy_fn)(void* ctx) = nullptr;
    alignas(alignof(std::max_align_t)) uint8_t callable_storage[MaxCallableSize];
  };

  TransportT* transport_;
  MessageInfoFn get_message_info_;
  Slot slots_[MaxSubscriptions];
  RxType rx_;  // the reader, or the node that owns it
  void (*error_fn_)(const char*, void*) = nullptr;
  void* error_ctx_ = nullptr;
  void (*close_fn_)(void*) = nullptr;
  void* close_ctx_ = nullptr;
#ifndef SF_DISABLE_SYSTEM_FRAMES
  structframe::NodeCallbacks node_events_{};
  uint32_t (*clock_fn_)(void*) = nullptr;
  void* clock_ctx_ = nullptr;
  uint32_t last_poll_ms_ = 0;
  size_t last_write_ = 0;  // bytes the transport took on the node's last write
#endif

  // -----------------------------------------------------------------------
  // Internal helpers
  // -----------------------------------------------------------------------

  static RxType MakeRx(MessageInfoFn get_message_info) {
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if constexpr (kHasNode) return NodeType(get_message_info, structframe::NodeCallbacks{});
    else return Reader(get_message_info);
#else
    return Reader(get_message_info);
#endif
  }

  Reader& ReaderRef() {
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if constexpr (kHasNode) return rx_.reader();
    else return rx_;
#else
    return rx_;
#endif
  }

  template <typename TMessage>
  static size_t EncodeMessage(uint8_t* frame_buf, const TMessage& message, uint8_t seq, uint8_t sys_id,
                              uint8_t comp_id) {
    if constexpr (Config::has_length || Config::has_crc) {
      return structframe::FrameEncoderWithCrc<Config>::encode(frame_buf, MaxFrameSize, message, seq, sys_id,
                                                              comp_id);
    } else {
      (void)seq;
      (void)sys_id;
      (void)comp_id;
      return structframe::FrameEncoderMinimal<Config>::encode(frame_buf, MaxFrameSize, message);
    }
  }

  template <typename TMessage>
  SendResult SendWithHeader(const TMessage& message, uint8_t seq, uint8_t sys_id, uint8_t comp_id) {
    uint8_t frame_buf[MaxFrameSize];
    const size_t framedLen = EncodeMessage(frame_buf, message, seq, sys_id, comp_id);
    if (framedLen == 0) return {false, 0, 0, SendError::EncodeFailed};
    const size_t written = transport_->Send(frame_buf, framedLen);
    const bool ok = (written == framedLen);
    return {ok, framedLen, written, ok ? SendError::None : SendError::PartialWrite};
  }

#ifndef SF_DISABLE_SYSTEM_FRAMES
  SendResult SendThroughNode(const uint8_t* frame, size_t len, SendError encode_error) {
    if (len == 0) return {false, 0, 0, encode_error};
    last_write_ = 0;
    const bool ok = rx_.send_frame(frame, len);
    return {ok, len, last_write_, ok ? SendError::None : SendError::PartialWrite};
  }

  static bool NodeWrite(void* ctx, const uint8_t* data, size_t len) {
    auto* self = static_cast<StructFrameSdkT*>(ctx);
    self->last_write_ = self->transport_ != nullptr ? self->transport_->Send(data, len) : 0;
    return self->last_write_ == len;
  }

  void FeedNode(const uint8_t* data, size_t length, uint32_t now_ms) {
    if constexpr (kHasNode) {
      rx_.feed_frames(data, length, now_ms, [this](const FrameMsgInfo& frame) { Dispatch(frame); });
    }
  }
#endif

  template <typename T>
  static constexpr bool IsVariableMessage() {
    if constexpr (requires { T::IS_VARIABLE; }) {
      return T::IS_VARIABLE;
    } else {
      return false;
    }
  }

  static size_t EncodeRawFrame(uint16_t msgId, const uint8_t* data, size_t dataLen, uint8_t* output,
                               size_t outputMaxLen, MessageInfoFn get_message_info, uint8_t seq = 0,
                               uint8_t sys_id = 0, uint8_t comp_id = 0) {
    if (get_message_info == nullptr) return 0;

    const auto info = get_message_info(msgId);
    if (!info.valid) return 0;

    const size_t total = Config::overhead + dataLen;
    if (outputMaxLen < total || dataLen > Config::max_payload) return 0;

    size_t idx = 0;

    if constexpr (Config::num_start_bytes >= 1) output[idx++] = Config::computed_start_byte1();
    if constexpr (Config::num_start_bytes >= 2) output[idx++] = Config::computed_start_byte2();

    const size_t crc_start = idx;

    if constexpr (Config::has_seq) output[idx++] = seq;
    if constexpr (Config::has_sys_id) output[idx++] = sys_id;
    if constexpr (Config::has_comp_id) output[idx++] = comp_id;

    if constexpr (Config::has_length) {
      if constexpr (Config::length_bytes == 1) {
        output[idx++] = static_cast<uint8_t>(dataLen & 0xFF);
      } else {
        output[idx++] = static_cast<uint8_t>(dataLen & 0xFF);
        output[idx++] = static_cast<uint8_t>((dataLen >> 8) & 0xFF);
      }
    }

    if constexpr (Config::has_pkg_id) output[idx++] = static_cast<uint8_t>((msgId >> 8) & 0xFF);
    output[idx++] = static_cast<uint8_t>(msgId & 0xFF);

    std::memcpy(output + idx, data, dataLen);
    idx += dataLen;

    if constexpr (Config::has_crc) {
      size_t crc_len = idx - crc_start;
      size_t effective_base = crc_len;
      if constexpr (Config::has_length) {
        if (info.base_size <= dataLen) {
          effective_base = (crc_len - dataLen) + info.base_size;
        }
      }
      auto ck =
          structframe::fletcher_checksum_ext(output + crc_start, effective_base, crc_len, info.magic1, info.magic2);
      output[idx++] = ck.byte1;
      output[idx++] = ck.byte2;
    }

    return idx;
  }

  size_t FindFreeSlot() const {
    for (size_t i = 0; i < MaxSubscriptions; ++i) {
      if (!slots_[i].active) return i;
    }
    return SubscriptionHandle::INVALID;
  }

  void DestroySlot(size_t idx) {
    Slot& slot = slots_[idx];
    if (slot.active && slot.destroy_fn != nullptr) {
      slot.destroy_fn(slot.callable_storage);
    }
    slot.active = false;
    slot.match_all = false;
    slot.dispatch_bytes = nullptr;
    slot.dispatch_typed = nullptr;
    slot.dispatch_frame_info = nullptr;
    slot.destroy_fn = nullptr;
  }

  void Dispatch(const FrameMsgInfo& frame) {
    const uint16_t msg_id = frame.msg_id;
    for (size_t i = 0; i < MaxSubscriptions; ++i) {
      Slot& slot = slots_[i];
      if (!slot.active) {
        continue;
      }

      if (slot.dispatch_frame_info != nullptr && slot.match_all) {
        slot.dispatch_frame_info(frame, slot.callable_storage);
      }

      if (frame.valid && !slot.match_all && slot.msg_id == msg_id && slot.dispatch_bytes != nullptr) {
        slot.dispatch_bytes(frame.msg_data, frame.msg_len, msg_id, slot.callable_storage);
      }
    }
  }

  static void DataCallbackWrapper(const uint8_t* data, size_t length, void* user_data) {
    static_cast<StructFrameSdkT*>(user_data)->Feed(data, length);
  }

  static void ErrorCallbackWrapper(const char* msg, void* user_data) {
    auto* self = static_cast<StructFrameSdkT*>(user_data);
    if (self->error_fn_ != nullptr) self->error_fn_(msg, self->error_ctx_);
  }

  static void CloseCallbackWrapper(void* user_data) {
    auto* self = static_cast<StructFrameSdkT*>(user_data);
    self->ReaderRef().reset();  // drop a partial frame of the closed connection
    if (self->close_fn_ != nullptr) self->close_fn_(self->close_ctx_);
  }
};

}  // namespace sdk
}  // namespace structframe
