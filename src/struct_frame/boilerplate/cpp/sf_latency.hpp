/* Struct-frame boilerplate: latency probe, round-trip times measured with Ping/Pong
 * (conformance section 9.6).
 *
 * Every node answers Pings (SystemNode::respond_to_ping, on by default). A LatencyProbe on the
 * measuring side sends Pings carrying its own microsecond clock and turns the Pongs into
 * round-trip times. Like the node it is sans-IO: it reads time only from the clock function you
 * give it (a u64 microsecond count that does not wrap) and sends through the node. No heap and
 * no virtual functions: the outstanding Pings and the round-trip samples live in fixed arrays
 * sized by template parameters. Mirrors the Python runtime's latency.py.
 *
 *   static uint64_t clock_us(void*) { ... }                      // monotonic microseconds
 *   structframe::LatencyProbe<decltype(node)> probe(node, clock_us, nullptr, 2, 1, 32);
 *   probe.send();          // repeat at your interval; feed and poll the node as usual
 *   probe.expire();        // count Pings that never got an answer
 *   structframe::LatencyReport r = probe.report();
 *
 * The probe registers a handler for Pong in the node (see sf_node.hpp): keep it alive (and
 * unmoved: it cannot be copied or moved) while the node runs; the destructor removes it.
 */

#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <utility>

#include "sf_node.hpp"

namespace structframe {

/** Statistics of a probe's round-trip times, in microseconds. */
struct LatencyReport {
  uint32_t sent = 0;
  uint32_t received = 0;
  uint32_t lost = 0;
  uint32_t late = 0;
  uint64_t min_us = 0;
  uint64_t max_us = 0;
  double mean_us = 0.0;
  uint64_t p50_us = 0;
  uint64_t p95_us = 0;
  uint64_t p99_us = 0;
  double jitter_us = 0.0;
};

/** Nearest rank: the value at index ceil(p/100 x n) - 1 of the ascending array (0 if empty). */
inline uint64_t latency_percentile(const uint64_t* ascending, size_t n, unsigned p) {
  if (n == 0) return 0;
  size_t rank = (static_cast<size_t>(p) * n + 99) / 100;
  if (rank < 1) rank = 1;
  return ascending[rank - 1];
}

/**
 * A LatencyReport from n (seq, rtt_us) pairs (reordered in place by sequence number; scratch
 * holds n values). Jitter is the mean absolute difference of consecutive round-trip times in
 * sequence order.
 */
inline LatencyReport latency_summarize(std::pair<uint32_t, uint64_t>* rtts_by_seq, size_t n, uint64_t* scratch,
                                       uint32_t sent, uint32_t lost, uint32_t late) {
  LatencyReport r;
  r.sent = sent;
  r.received = static_cast<uint32_t>(n);
  r.lost = lost;
  r.late = late;
  if (n == 0) return r;
  std::sort(rtts_by_seq, rtts_by_seq + n);
  uint64_t sum = 0;
  uint64_t diffs = 0;
  for (size_t i = 0; i < n; i++) {
    const uint64_t rtt = rtts_by_seq[i].second;
    scratch[i] = rtt;
    sum += rtt;
    if (i > 0) {
      const uint64_t prev = rtts_by_seq[i - 1].second;
      diffs += rtt > prev ? rtt - prev : prev - rtt;
    }
  }
  r.mean_us = static_cast<double>(sum) / static_cast<double>(n);
  if (n > 1) r.jitter_us = static_cast<double>(diffs) / static_cast<double>(n - 1);
  std::sort(scratch, scratch + n);
  r.min_us = scratch[0];
  r.max_us = scratch[n - 1];
  r.p50_us = latency_percentile(scratch, n, 50);
  r.p95_us = latency_percentile(scratch, n, 95);
  r.p99_us = latency_percentile(scratch, n, 99);
  return r;
}

/**
 * Sends Pings through a node and measures the answers.
 *
 * (target_sys, target_comp) is the node that should answer; (0, 0) asks any node, and then a
 * Pong from anyone counts. padding bytes (0, 1, 2, ...) ride in each Ping's tail and come back
 * in the Pong (a responder whose profile cannot carry them answers without); construct the
 * probe with at most the Ping tail limit of the node's profile (ok() is false otherwise and
 * send() refuses). A Ping still unanswered after timeout_us is lost at the next expire(); its
 * Pong, should it come, counts as late, as does a Pong for a sequence number the probe never
 * sent or already counted.
 *
 * Template parameters:
 *   Node           - the SystemNode type
 *   MaxOutstanding - Pings awaiting an answer at once; send() returns false when all are in use
 *   MaxSamples     - round-trip times kept for the statistics; answers beyond it still count
 *                    in received but not in the times (call reset() between runs)
 */
template <typename Node, size_t MaxOutstanding = 64, size_t MaxSamples = 1024>
class LatencyProbe {
  static_assert(MaxOutstanding > 0 && MaxSamples > 0, "LatencyProbe needs room");

 public:
  using ClockFn = uint64_t (*)(void* ctx);

  uint8_t target_sys;
  uint8_t target_comp;
  uint64_t timeout_us;
  /** Called for each matched Pong with (seq, rtt_us); null = not interested. */
  void (*on_pong)(void* ctx, uint32_t seq, uint64_t rtt_us) = nullptr;
  void* on_pong_ctx = nullptr;

  LatencyProbe(Node& node, ClockFn clock_us, void* clock_ctx = nullptr, uint8_t target_sys_ = 0,
               uint8_t target_comp_ = 0, size_t padding = 0, uint64_t timeout_us_ = 1000000)
      : target_sys(target_sys_),
        target_comp(target_comp_),
        timeout_us(timeout_us_),
        node_(node),
        clock_(clock_us),
        clock_ctx_(clock_ctx),
        padding_(padding) {
    ok_ = padding <= system_frames::tail_limit<typename Node::config_type>(sf_system::Ping::MSG_ID);
    node_.register_handler(sf_system::Pong::MSG_ID, &LatencyProbe::on_pong_cb, this, 0);
  }
  ~LatencyProbe() { node_.unregister_handler(sf_system::Pong::MSG_ID, this); }
  LatencyProbe(const LatencyProbe&) = delete;
  LatencyProbe& operator=(const LatencyProbe&) = delete;

  /** False when padding exceeds the Ping tail limit of the node's profile. */
  bool ok() const { return ok_; }

  /** Send the next Ping. Returns false (using no sequence number) when the link would block,
   * every outstanding slot is in use, or the padding is too large. */
  bool send() {
    using Config = typename Node::config_type;
    constexpr size_t kRoom = system_frames::tail_room<Config>(sf_system::Ping::MAX_SIZE);
    if (!ok_ || outstanding_count_ >= MaxOutstanding) return false;
    uint8_t tail[kRoom > 0 ? kRoom : 1];
    for (size_t i = 0; i < padding_ && i < kRoom; i++) tail[i] = static_cast<uint8_t>(i & 0xFF);
    const uint64_t now = clock_(clock_ctx_);
    sf_system::Ping ping{};
    ping.t_send_us = now;
    ping.seq = seq_;
    ping.target_sys = target_sys;
    ping.target_comp = target_comp;
    // Recorded before sending: on an in-process link the Pong can arrive inside the write.
    outstanding_[outstanding_count_++] = Outstanding{seq_, now};
    sent_++;
    if (!node_.send_system(ping, padding_ ? tail : nullptr, padding_)) {
      take(seq_, nullptr);
      sent_--;
      return false;
    }
    seq_++;
    return true;
  }

  /** Count Pings older than timeout_us as lost; returns how many were lost now. */
  uint32_t expire() {
    const uint64_t now = clock_(clock_ctx_);
    uint32_t n = 0;
    size_t j = 0;
    for (size_t i = 0; i < outstanding_count_; i++) {
      // Python compares unbounded ints: a send time after now is never expired.
      if (now > outstanding_[i].t_us && now - outstanding_[i].t_us > timeout_us) {
        n++;
      } else {
        outstanding_[j++] = outstanding_[i];
      }
    }
    outstanding_count_ = j;
    lost_ += n;
    return n;
  }

  /** Pings awaiting an answer. */
  size_t outstanding() const { return outstanding_count_; }

  LatencyReport report() {
    for (size_t i = 0; i < sample_count_; i++) sorted_[i] = samples_[i];
    LatencyReport r = latency_summarize(sorted_, sample_count_, scratch_, sent_, lost_, late_);
    r.received += overflow_;
    return r;
  }

  /** Forget every Ping and statistic (the sequence number continues). */
  void reset() {
    outstanding_count_ = sample_count_ = 0;
    sent_ = lost_ = late_ = overflow_ = 0;
  }

 private:
  struct Outstanding {
    uint32_t seq;
    uint64_t t_us;
  };

  bool take(uint32_t seq, uint64_t* t_us) {
    for (size_t i = 0; i < outstanding_count_; i++) {
      if (outstanding_[i].seq == seq) {
        if (t_us) *t_us = outstanding_[i].t_us;
        for (size_t j = i + 1; j < outstanding_count_; j++) outstanding_[j - 1] = outstanding_[j];
        outstanding_count_--;
        return true;
      }
    }
    return false;
  }

  void handle_pong(const FrameMsgInfo& frame) {
    if ((target_sys != 0 || target_comp != 0) &&
        (frame.system_id != target_sys || frame.component_id != target_comp))
      return;
    sf_system::Pong pong;
    pong.deserialize(frame);
    uint64_t sent_at = 0;
    if (!take(pong.seq, &sent_at)) {
      late_++;
      return;
    }
    const uint64_t now = clock_(clock_ctx_);
    const uint64_t rtt = now > pong.t_send_us ? now - pong.t_send_us : 0;
    if (sample_count_ < MaxSamples) {
      samples_[sample_count_++] = {pong.seq, rtt};
    } else {
      overflow_++;
    }
    if (on_pong) on_pong(on_pong_ctx, pong.seq, rtt);
  }

  static void on_pong_cb(void* c, const FrameMsgInfo& f, const uint8_t*, size_t, uint32_t) {
    static_cast<LatencyProbe*>(c)->handle_pong(f);
  }

  Node& node_;
  ClockFn clock_;
  void* clock_ctx_;
  size_t padding_;
  bool ok_ = true;
  uint32_t seq_ = 0;
  Outstanding outstanding_[MaxOutstanding]{};
  size_t outstanding_count_ = 0;
  std::pair<uint32_t, uint64_t> samples_[MaxSamples]{};
  std::pair<uint32_t, uint64_t> sorted_[MaxSamples]{};
  uint64_t scratch_[MaxSamples]{};
  size_t sample_count_ = 0;
  uint32_t sent_ = 0;
  uint32_t lost_ = 0;
  uint32_t late_ = 0;
  uint32_t overflow_ = 0;
};

}  // namespace structframe
