/* Struct-frame boilerplate: link tests, throughput and integrity sessions between two nodes
 * (conformance section 9.7).
 *
 * A session is started by an initiator (LinkTestRunner) and served by a responder
 * (LinkTestResponder). Data frames are LinkTestData messages whose tail is a pseudo-random
 * pattern (prbs) both sides can compute, so the receiving side tells received, lost, duplicate,
 * reordered and corrupted frames apart exactly (LinkTestCounter).
 *
 * Modes: Uplink (the initiator sends, the responder counts and reports), Downlink (the
 * responder sends, the initiator counts) and Echo (the initiator sends, the responder sends
 * each frame back, the initiator counts). Everything is sans-IO and runs inside a SystemNode
 * (sf_node.hpp): the classes register handlers and a poller with the node, whose poll() drives
 * the senders; they read time only from the node's milliseconds and, on the runner, a
 * microsecond clock function. No heap and no virtual functions: the counter's 256-number
 * window is a bitmap, data tails are built on the stack. Mirrors the Python runtime's
 * link_test.py; tests/test_node_cross_lang.py compares them.
 *
 *   structframe::LinkTestResponder<decltype(node)> responder(node);      // serve sessions
 *
 *   static uint64_t clock_us(void*) { ... }                               // monotonic us
 *   structframe::LinkTestRunner<decltype(node)> runner(node, clock_us, nullptr, 2, 1);
 *   runner.start(sf_system::LinkTestMode::Uplink, 1, 1, 64, 1000);
 *   // keep feeding and polling the node; when runner.sending_done(): runner.stop();
 *   // runner.state() == LinkTestState::Done -> runner.result()
 *
 * The services register handlers for their SYS_MSG_IDs in the node (see sf_node.hpp): keep
 * each object alive (and unmoved: they cannot be copied or moved) while the node runs; the
 * destructor removes its handlers and poller.
 */

#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>

#include "sf_node.hpp"

namespace structframe {
namespace link_test {

inline constexpr int64_t WINDOW = 256;        // sequence numbers remembered below the highest one
inline constexpr int MAX_BURST = 32;          // data frames a sender writes per poll at most
inline constexpr uint32_t IDLE_GRACE_MS = 2000;  // a responder ends a session after duration_ms + this

inline constexpr uint32_t splitmix32(uint32_t x) {
  x += 0x9E3779B9u;
  x ^= x >> 16;
  x *= 0x85EBCA6Bu;
  x ^= x >> 13;
  x *= 0xC2B2AE35u;
  x ^= x >> 16;
  return x;
}

/** The pattern generator of data frame seq: xorshift32 seeded from (seed, test_id, seq). */
class Prbs {
 public:
  Prbs(uint32_t seed, uint8_t test_id, uint32_t seq) {
    x_ = splitmix32(splitmix32(seed ^ test_id) ^ seq);
    if (x_ == 0) x_ = 0x9E3779B9u;
  }
  uint8_t next() {
    x_ ^= x_ << 13;
    x_ ^= x_ >> 17;
    x_ ^= x_ << 5;
    return static_cast<uint8_t>(x_ & 0xFF);
  }

 private:
  uint32_t x_;
};

}  // namespace link_test

/** Write the n-byte pattern of data frame seq to out. */
inline void prbs(uint32_t seed, uint8_t test_id, uint32_t seq, uint8_t* out, size_t n) {
  link_test::Prbs g(seed, test_id, seq);
  for (size_t i = 0; i < n; i++) out[i] = g.next();
}

/** True when data[0..n) is the n-byte pattern of data frame seq. */
inline bool prbs_matches(uint32_t seed, uint8_t test_id, uint32_t seq, const uint8_t* data, size_t n) {
  link_test::Prbs g(seed, test_id, seq);
  for (size_t i = 0; i < n; i++) {
    if (data[i] != g.next()) return false;
  }
  return true;
}

/** The receiving side's counters (9.7). Feed every data frame of the session to add(). */
class LinkTestCounter {
 public:
  uint32_t seed = 0;
  uint8_t test_id = 0;
  uint16_t payload_size = 0;
  uint32_t frame_count = 0;
  uint32_t crc_start = 0;
  uint32_t sync_start = 0;
  int64_t highest = -1;
  int64_t missing = 0;
  uint64_t received = 0;
  uint64_t corrupted = 0;
  uint64_t duplicate = 0;
  uint64_t reordered = 0;
  uint64_t bytes_received = 0;
  bool has_first = false;
  uint64_t first_us = 0;
  uint64_t last_us = 0;

  LinkTestCounter() = default;
  LinkTestCounter(uint32_t seed_, uint8_t test_id_, uint16_t payload_size_, uint32_t frame_count_,
                  uint32_t crc_start_ = 0, uint32_t sync_start_ = 0)
      : seed(seed_),
        test_id(test_id_),
        payload_size(payload_size_),
        frame_count(frame_count_),
        crc_start(crc_start_),
        sync_start(sync_start_) {}

  void add(uint32_t seq, const uint8_t* tail, size_t tail_size, uint64_t wire_len, uint64_t now_us) {
    if (tail_size != payload_size || !prbs_matches(seed, test_id, seq, tail, tail_size)) {
      corrupted++;
      return;
    }
    const int64_t s = seq;
    if (s > highest) {
      missing += s - highest - 1;
      // Forget the numbers that fall out of (s - WINDOW, s]: they share bits with highest+1..s.
      if (s - highest >= link_test::WINDOW) {
        std::memset(seen_, 0, sizeof(seen_));
      } else {
        for (int64_t k = highest + 1; k <= s; k++) clear_bit(k);
      }
      highest = s;
      set_bit(s);
    } else if (s > highest - link_test::WINDOW) {
      if (test_bit(s)) {
        duplicate++;
        return;
      }
      reordered++;
      missing--;
      set_bit(s);
    } else {
      duplicate++;  // older than the window: cannot be told apart
      return;
    }
    received++;
    bytes_received += wire_len;
    if (!has_first) {
      has_first = true;
      first_us = now_us;
    }
    last_us = now_us;
  }

  int64_t lost() const {
    int64_t n = missing;
    if (frame_count && highest + 1 < static_cast<int64_t>(frame_count)) n += frame_count - (highest + 1);
    return n;
  }

  sf_system::LinkTestReport report(uint32_t crc_now = 0, uint32_t sync_now = 0) const {
    sf_system::LinkTestReport r{};
    r.bytes_received = bytes_received;
    r.frames_received = static_cast<uint32_t>(received);
    r.frames_corrupted = static_cast<uint32_t>(corrupted);
    r.frames_lost = static_cast<uint32_t>(lost());
    r.frames_duplicate = static_cast<uint32_t>(duplicate);
    r.frames_reordered = static_cast<uint32_t>(reordered);
    r.first_to_last_us = static_cast<uint32_t>(has_first ? last_us - first_us : 0);
    r.crc_failures = crc_now - crc_start;
    r.sync_recoveries = sync_now - sync_start;
    r.test_id = test_id;
    return r;
  }

 private:
  // Bit (seq mod WINDOW) is set for the numbers received in (highest - WINDOW, highest].
  uint64_t seen_[link_test::WINDOW / 64]{};
  static_assert((link_test::WINDOW & (link_test::WINDOW - 1)) == 0, "WINDOW must be a power of two");
  static size_t idx(int64_t s) { return static_cast<size_t>(s & (link_test::WINDOW - 1)); }  // s mod WINDOW
  void set_bit(int64_t s) { seen_[idx(s) / 64] |= uint64_t{1} << (idx(s) % 64); }
  void clear_bit(int64_t s) { seen_[idx(s) / 64] &= ~(uint64_t{1} << (idx(s) % 64)); }
  bool test_bit(int64_t s) const { return (seen_[idx(s) / 64] >> (idx(s) % 64)) & 1u; }
};

namespace link_test {

template <typename Node>
inline void snapshot(const Node& node, uint32_t& crc, uint32_t& sync) {
  const NodeDiagnostics d = node.diagnostics();
  crc = d.cnt_crc_failures;
  sync = d.cnt_sync_recoveries;
}

template <typename Node>
inline size_t data_tail_limit() {
  return system_frames::tail_limit<typename Node::config_type>(sf_system::LinkTestData::MSG_ID);
}

/* Sends a session's data frames from poll: paced at rate_hz (0 = as fast as the link accepts,
 * at most MAX_BURST per poll), until frame_count frames or duration_ms (0 = unlimited). A
 * refused frame is retried on the next poll, never skipped. */
template <typename Node>
class DataSender {
 public:
  sf_system::LinkTestStart start{};
  uint32_t start_ms = 0;
  uint32_t next_seq = 0;
  bool done = false;

  void begin(const sf_system::LinkTestStart& s, uint32_t now_ms) {
    start = s;
    start_ms = now_ms;
    next_seq = 0;
    done = false;
  }

  int poll(Node& node, uint32_t now_ms) {
    using Config = typename Node::config_type;
    constexpr size_t kRoom = system_frames::tail_room<Config>(sf_system::LinkTestData::MAX_SIZE);
    uint8_t tail[kRoom > 0 ? kRoom : 1];
    const sf_system::LinkTestStart& s = start;
    int sent = 0;
    while (!done && sent < MAX_BURST) {
      if (s.frame_count && next_seq >= s.frame_count) {
        done = true;
        break;
      }
      if (s.duration_ms && static_cast<int64_t>(u32_diff(now_ms, start_ms)) >= static_cast<int64_t>(s.duration_ms)) {
        done = true;
        break;
      }
      if (s.rate_hz) {
        const uint32_t due = static_cast<uint32_t>(start_ms + static_cast<uint64_t>(next_seq) * 1000u / s.rate_hz);
        if (u32_diff(now_ms, due) < 0) break;
      }
      // A payload larger than the profile carries cannot be sent (the responder refuses such
      // a Start with TooLarge); the frame then fails to encode and is retried like a refusal.
      const size_t n = s.payload_size <= kRoom ? s.payload_size : 0;
      if (n != s.payload_size) break;
      prbs(s.seed, s.test_id, next_seq, tail, n);
      sf_system::LinkTestData data{};
      data.seq = next_seq;
      data.test_id = s.test_id;
      if (!node.send_system(data, n ? tail : nullptr, n)) break;
      next_seq++;
      sent++;
    }
    return sent;
  }
};

}  // namespace link_test

/**
 * Serves link-test sessions on a node (one at a time). Constructing it registers handlers for
 * LinkTestStart, LinkTestData and LinkTestStop (capability LinkTest in the node's heartbeats)
 * and a poller; the destructor removes them.
 */
template <typename Node>
class LinkTestResponder {
 public:
  explicit LinkTestResponder(Node& node) : node_(node) {
    const uint8_t cap = static_cast<uint8_t>(sf_system::Capability::LinkTest);
    node_.register_handler(sf_system::LinkTestStart::MSG_ID, &LinkTestResponder::on_start_cb, this, cap);
    node_.register_handler(sf_system::LinkTestData::MSG_ID, &LinkTestResponder::on_data_cb, this, cap);
    node_.register_handler(sf_system::LinkTestStop::MSG_ID, &LinkTestResponder::on_stop_cb, this, cap);
    node_.add_poller(&LinkTestResponder::poll_cb, this);
  }
  ~LinkTestResponder() {
    node_.unregister_handler(sf_system::LinkTestStart::MSG_ID, this);
    node_.unregister_handler(sf_system::LinkTestData::MSG_ID, this);
    node_.unregister_handler(sf_system::LinkTestStop::MSG_ID, this);
    node_.remove_poller(&LinkTestResponder::poll_cb, this);
  }
  LinkTestResponder(const LinkTestResponder&) = delete;
  LinkTestResponder& operator=(const LinkTestResponder&) = delete;

  /** True while a session runs. */
  bool active() const { return active_; }
  /** The running (or last) session's Start. */
  const sf_system::LinkTestStart& session_start() const { return start_; }

 private:
  using Mode = sf_system::LinkTestMode;
  using Status = sf_system::LinkTestStatus;

  static bool same_start(const sf_system::LinkTestStart& a, const sf_system::LinkTestStart& b) {
    uint8_t x[sf_system::LinkTestStart::MAX_SIZE], y[sf_system::LinkTestStart::MAX_SIZE];
    a.serialize(x);
    b.serialize(y);
    return std::memcmp(x, y, sizeof(x)) == 0;
  }

  void ack(uint8_t test_id, Status status) {
    sf_system::LinkTestAck a{};
    a.max_tail = static_cast<uint16_t>(link_test::data_tail_limit<Node>());
    a.test_id = test_id;
    a.status = static_cast<uint8_t>(status);
    node_.send_system(a);
  }

  bool from_peer(const FrameMsgInfo& frame) const {
    return frame.system_id == peer_sys_ && frame.component_id == peer_comp_;
  }

  void on_start(const FrameMsgInfo& frame, uint32_t now_ms) {
    sf_system::LinkTestStart start;
    start.deserialize(frame);
    if (!node_.addressed_to_me(start.target_sys, start.target_comp)) return;
    if (active_) {
      const bool same = from_peer(frame) && same_start(start_, start);
      ack(start.test_id, same ? Status::Ok : Status::Busy);
      return;
    }
    Status status;
    if (start.mode != static_cast<uint8_t>(Mode::Uplink) && start.mode != static_cast<uint8_t>(Mode::Downlink) &&
        start.mode != static_cast<uint8_t>(Mode::Echo)) {
      status = Status::Unsupported;
    } else if (start.payload_size > link_test::data_tail_limit<Node>()) {
      status = Status::TooLarge;
    } else {
      status = Status::Ok;
      active_ = true;
      peer_sys_ = frame.system_id;
      peer_comp_ = frame.component_id;
      start_ = start;
      last_ms_ = now_ms;
      counting_ = start.mode == static_cast<uint8_t>(Mode::Uplink);
      sending_ = start.mode == static_cast<uint8_t>(Mode::Downlink);
      if (counting_) {
        uint32_t crc, sync;
        link_test::snapshot(node_, crc, sync);
        counter_ = LinkTestCounter(start.seed, start.test_id, start.payload_size, start.frame_count, crc, sync);
      }
      if (sending_) sender_.begin(start, now_ms);
      has_last_report_ = false;
    }
    ack(start.test_id, status);
  }

  void on_data(const FrameMsgInfo& frame, const uint8_t* tail, size_t tail_size, uint32_t now_ms) {
    sf_system::LinkTestData data;
    data.deserialize(frame);
    if (!active_ || data.test_id != start_.test_id || !from_peer(frame)) return;
    last_ms_ = now_ms;
    if (start_.mode == static_cast<uint8_t>(Mode::Uplink)) {
      counter_.add(data.seq, tail, tail_size, frame.frame_size, static_cast<uint64_t>(now_ms) * 1000u);
    } else if (start_.mode == static_cast<uint8_t>(Mode::Echo)) {
      node_.send_system(data, tail, tail_size);  // sent back unchanged; refused echoes are dropped
    }
  }

  void on_stop(const FrameMsgInfo& frame) {
    sf_system::LinkTestStop stop;
    stop.deserialize(frame);
    if (!active_) {
      if (has_last_report_ && last_report_.test_id == stop.test_id) node_.send_system(last_report_);
      return;
    }
    if (stop.test_id != start_.test_id || !from_peer(frame)) return;
    if (counting_) {
      uint32_t crc, sync;
      link_test::snapshot(node_, crc, sync);
      last_report_ = counter_.report(crc, sync);
      has_last_report_ = true;
      node_.send_system(last_report_);
    }
    active_ = false;
  }

  void poll(uint32_t now_ms) {
    if (!active_) return;
    if (sending_ && !sender_.done) {
      if (sender_.poll(node_, now_ms)) last_ms_ = now_ms;
    } else if (static_cast<int64_t>(u32_diff(now_ms, last_ms_)) >
               static_cast<int64_t>(start_.duration_ms) + link_test::IDLE_GRACE_MS) {
      active_ = false;  // the initiator went away
    }
  }

  static void on_start_cb(void* c, const FrameMsgInfo& f, const uint8_t*, size_t, uint32_t now_ms) {
    static_cast<LinkTestResponder*>(c)->on_start(f, now_ms);
  }
  static void on_data_cb(void* c, const FrameMsgInfo& f, const uint8_t* t, size_t n, uint32_t now_ms) {
    static_cast<LinkTestResponder*>(c)->on_data(f, t, n, now_ms);
  }
  static void on_stop_cb(void* c, const FrameMsgInfo& f, const uint8_t*, size_t, uint32_t) {
    static_cast<LinkTestResponder*>(c)->on_stop(f);
  }
  static void poll_cb(void* c, uint32_t now_ms) { static_cast<LinkTestResponder*>(c)->poll(now_ms); }

  Node& node_;
  bool active_ = false;
  uint8_t peer_sys_ = 0;
  uint8_t peer_comp_ = 0;
  sf_system::LinkTestStart start_{};
  uint32_t last_ms_ = 0;
  bool counting_ = false;
  bool sending_ = false;
  LinkTestCounter counter_{};
  link_test::DataSender<Node> sender_{};
  bool has_last_report_ = false;  // last_report_ is resent when a Stop is repeated
  sf_system::LinkTestReport last_report_{};
};

/** A finished session: the receiving side's report plus derived rates. */
struct LinkTestResult {
  uint8_t status = 0;  // a LinkTestStatus value
  bool has_report = false;
  sf_system::LinkTestReport report{};
  uint16_t payload_size = 0;

  double bytes_per_s() const {
    return has_report && report.first_to_last_us
               ? static_cast<double>(report.bytes_received) * 1e6 / report.first_to_last_us
               : 0.0;
  }
  double frames_per_s() const {
    return has_report && report.first_to_last_us
               ? static_cast<double>(report.frames_received) * 1e6 / report.first_to_last_us
               : 0.0;
  }
  double goodput_bytes_per_s() const {
    return has_report && report.first_to_last_us
               ? static_cast<double>(report.frames_received) * payload_size * 1e6 / report.first_to_last_us
               : 0.0;
  }
  /** Integrity: no corrupted, lost or duplicate frames. */
  bool passed() const {
    return status == static_cast<uint8_t>(sf_system::LinkTestStatus::Ok) && has_report &&
           report.frames_corrupted == 0 && report.frames_lost == 0 && report.frames_duplicate == 0;
  }
};

/** States of a LinkTestRunner. */
enum class LinkTestState : uint8_t { Idle, Starting, Running, Stopping, Done, Failed };

/** Lower-case name of a state ("idle", "starting", "running", "stopping", "done", "failed"). */
inline const char* LinkTestState_to_string(LinkTestState s) {
  switch (s) {
    case LinkTestState::Idle: return "idle";
    case LinkTestState::Starting: return "starting";
    case LinkTestState::Running: return "running";
    case LinkTestState::Stopping: return "stopping";
    case LinkTestState::Done: return "done";
    case LinkTestState::Failed: return "failed";
  }
  return "unknown";
}

/** Events of a LinkTestRunner: plain function pointers sharing ctx (null = not interested). */
struct LinkTestRunnerCallbacks {
  void* ctx = nullptr;
  void (*on_ack)(void* ctx, uint8_t status, uint16_t max_tail) = nullptr;
  void (*on_done)(void* ctx, const LinkTestResult& result) = nullptr;
};

/**
 * Runs one link-test session at a time against (target_sys, target_comp) ((0, 0) = any node).
 *
 * start() sends LinkTestStart; once the responder acks Ok the session runs (the node's poll()
 * sends the data in Uplink and Echo). stop() ends it: in Uplink the result comes with the
 * responder's LinkTestReport, in Downlink and Echo it is counted here, with receive times from
 * clock_us (a u64 microsecond clock that does not wrap). Constructing it registers handlers for
 * LinkTestAck, LinkTestData and LinkTestReport and a poller; the destructor removes them.
 */
template <typename Node>
class LinkTestRunner {
 public:
  using ClockFn = uint64_t (*)(void* ctx);

  uint8_t target_sys;
  uint8_t target_comp;
  LinkTestRunnerCallbacks callbacks;

  LinkTestRunner(Node& node, ClockFn clock_us, void* clock_ctx = nullptr, uint8_t target_sys_ = 0,
                 uint8_t target_comp_ = 0)
      : target_sys(target_sys_), target_comp(target_comp_), node_(node), clock_(clock_us), clock_ctx_(clock_ctx) {
    node_.register_handler(sf_system::LinkTestAck::MSG_ID, &LinkTestRunner::on_ack_cb, this, 0);
    node_.register_handler(sf_system::LinkTestData::MSG_ID, &LinkTestRunner::on_data_cb, this, 0);
    node_.register_handler(sf_system::LinkTestReport::MSG_ID, &LinkTestRunner::on_report_cb, this, 0);
    node_.add_poller(&LinkTestRunner::poll_cb, this);
  }
  ~LinkTestRunner() {
    node_.unregister_handler(sf_system::LinkTestAck::MSG_ID, this);
    node_.unregister_handler(sf_system::LinkTestData::MSG_ID, this);
    node_.unregister_handler(sf_system::LinkTestReport::MSG_ID, this);
    node_.remove_poller(&LinkTestRunner::poll_cb, this);
  }
  LinkTestRunner(const LinkTestRunner&) = delete;
  LinkTestRunner& operator=(const LinkTestRunner&) = delete;

  /** Send LinkTestStart (again, to retry a Start whose Ack was lost). */
  bool start(uint8_t mode, uint8_t test_id = 1, uint32_t seed = 1, uint16_t payload_size = 64,
             uint32_t frame_count = 0, uint32_t duration_ms = 0, uint16_t rate_hz = 0) {
    start_ = sf_system::LinkTestStart{};
    start_.frame_count = frame_count;
    start_.duration_ms = duration_ms;
    start_.seed = seed;
    start_.payload_size = payload_size;
    start_.rate_hz = rate_hz;
    start_.test_id = test_id;
    start_.mode = mode;
    start_.target_sys = target_sys;
    start_.target_comp = target_comp;
    has_start_ = true;
    state_ = LinkTestState::Starting;
    result_ = LinkTestResult{};
    has_result_ = false;
    return node_.send_system(start_);
  }
  bool start(sf_system::LinkTestMode mode, uint8_t test_id = 1, uint32_t seed = 1, uint16_t payload_size = 64,
             uint32_t frame_count = 0, uint32_t duration_ms = 0, uint16_t rate_hz = 0) {
    return start(static_cast<uint8_t>(mode), test_id, seed, payload_size, frame_count, duration_ms, rate_hz);
  }

  /** Send LinkTestStop (again, to retry). Downlink and Echo finish at once. False when no
   * session runs or the link would block. */
  bool stop() {
    if (!has_start_ || (state_ != LinkTestState::Running && state_ != LinkTestState::Stopping)) return false;
    sf_system::LinkTestStop stop{};
    stop.test_id = start_.test_id;
    const bool ok = node_.send_system(stop);
    if (start_.mode == static_cast<uint8_t>(sf_system::LinkTestMode::Uplink)) {
      state_ = LinkTestState::Stopping;
    } else if (state_ == LinkTestState::Running) {
      uint32_t crc, sync;
      link_test::snapshot(node_, crc, sync);
      finish(true, counter_.report(crc, sync));
    }
    return ok;
  }

  LinkTestState state() const { return state_; }
  /** The status of the last Ack. */
  uint8_t status() const { return status_; }
  /** The responder's tail limit from the last Ack. */
  uint16_t max_tail() const { return max_tail_; }
  /** True once the session finished or failed; result() is then valid. */
  bool has_result() const { return has_result_; }
  const LinkTestResult& result() const { return result_; }
  /** True once every data frame this side sends went out (Uplink, Echo) or the side sends none
   * (Downlink). */
  bool sending_done() const { return !sending_ || sender_.done; }
  /** The counter of a Downlink or Echo session (null otherwise). */
  const LinkTestCounter* counter() const { return counting_ ? &counter_ : nullptr; }

 private:
  using Mode = sf_system::LinkTestMode;

  bool from_target(const FrameMsgInfo& frame) const {
    return (target_sys == 0 && target_comp == 0) ||
           (frame.system_id == target_sys && frame.component_id == target_comp);
  }

  void on_ack(const FrameMsgInfo& frame, uint32_t now_ms) {
    sf_system::LinkTestAck ack;
    ack.deserialize(frame);
    if (state_ != LinkTestState::Starting || ack.test_id != start_.test_id || !from_target(frame)) return;
    status_ = ack.status;
    max_tail_ = ack.max_tail;
    if (callbacks.on_ack) callbacks.on_ack(callbacks.ctx, ack.status, ack.max_tail);
    if (ack.status != static_cast<uint8_t>(sf_system::LinkTestStatus::Ok)) {
      state_ = LinkTestState::Failed;
      finish(false, sf_system::LinkTestReport{});
      return;
    }
    state_ = LinkTestState::Running;
    const uint8_t m = start_.mode;
    sending_ = m == static_cast<uint8_t>(Mode::Uplink) || m == static_cast<uint8_t>(Mode::Echo);
    counting_ = m == static_cast<uint8_t>(Mode::Downlink) || m == static_cast<uint8_t>(Mode::Echo);
    if (sending_) sender_.begin(start_, now_ms);
    if (counting_) {
      uint32_t crc, sync;
      link_test::snapshot(node_, crc, sync);
      counter_ = LinkTestCounter(start_.seed, start_.test_id, start_.payload_size, start_.frame_count, crc, sync);
    }
  }

  void on_data(const FrameMsgInfo& frame, const uint8_t* tail, size_t tail_size) {
    if (!counting_ || (state_ != LinkTestState::Running && state_ != LinkTestState::Stopping)) return;
    sf_system::LinkTestData data;
    data.deserialize(frame);
    if (data.test_id != start_.test_id || !from_target(frame)) return;
    counter_.add(data.seq, tail, tail_size, frame.frame_size, clock_(clock_ctx_));
  }

  void on_report(const FrameMsgInfo& frame) {
    sf_system::LinkTestReport report;
    report.deserialize(frame);
    if (state_ == LinkTestState::Stopping && start_.mode == static_cast<uint8_t>(Mode::Uplink) &&
        report.test_id == start_.test_id && from_target(frame)) {
      finish(true, report);
    }
  }

  void poll(uint32_t now_ms) {
    if (state_ == LinkTestState::Running && sending_) sender_.poll(node_, now_ms);
  }

  void finish(bool has_report, const sf_system::LinkTestReport& report) {
    if (has_report) state_ = LinkTestState::Done;
    result_.status = status_;
    result_.has_report = has_report;
    result_.report = report;
    result_.payload_size = has_start_ ? start_.payload_size : 0;
    has_result_ = true;
    if (callbacks.on_done) callbacks.on_done(callbacks.ctx, result_);
  }

  static void on_ack_cb(void* c, const FrameMsgInfo& f, const uint8_t*, size_t, uint32_t now_ms) {
    static_cast<LinkTestRunner*>(c)->on_ack(f, now_ms);
  }
  static void on_data_cb(void* c, const FrameMsgInfo& f, const uint8_t* t, size_t n, uint32_t) {
    static_cast<LinkTestRunner*>(c)->on_data(f, t, n);
  }
  static void on_report_cb(void* c, const FrameMsgInfo& f, const uint8_t*, size_t, uint32_t) {
    static_cast<LinkTestRunner*>(c)->on_report(f);
  }
  static void poll_cb(void* c, uint32_t now_ms) { static_cast<LinkTestRunner*>(c)->poll(now_ms); }

  Node& node_;
  ClockFn clock_;
  void* clock_ctx_;
  LinkTestState state_ = LinkTestState::Idle;
  uint8_t status_ = 0;
  uint16_t max_tail_ = 0;
  bool has_start_ = false;
  sf_system::LinkTestStart start_{};
  bool sending_ = false;
  bool counting_ = false;
  link_test::DataSender<Node> sender_{};
  LinkTestCounter counter_{};
  bool has_result_ = false;
  LinkTestResult result_{};
};

}  // namespace structframe
