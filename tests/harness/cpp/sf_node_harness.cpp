// C++ node harness: sf_node_harness <sys> <comp> <interval_ms> [k] [mode ...]
//
// Runs a SystemNode on the Network profile with heartbeats enabled over binary stdin/stdout,
// using the real monotonic clock, and prints its events on stderr (one line each, the node
// driver's "event ..." format, tests/node/README.md). Used by tests/harness/relay.py; mirrors
// tests/harness/py/sf_node_harness.py.
//
// Modes (after k):
//   none: answer Pings (always on) and serve link tests (LinkTestResponder).
//   latency <count> <target_sys> <target_comp> [padding]: once the target is up, send count
//     Pings 10 ms apart, wait 500 ms, expire, print the "latency ..." line and exit.
//   linktest <mode> <frames> <payload> <target_sys> <target_comp>: once the target is up, run
//     one link-test session (UPLINK 0, DOWNLINK 1, ECHO 2; rate unlimited), stop 300 ms after
//     the sending side is done, print the "event linktest_done ..." line and exit.
#include <atomic>
#include <chrono>
#include <cinttypes>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <optional>
#include <string>
#include <thread>

#include "sf_latency.hpp"
#include "sf_link_test.hpp"
#include "sf_node.hpp"

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#define read_stdin(buf, n) _read(0, (buf), static_cast<unsigned>(n))
#else
#include <csignal>
#include <unistd.h>
#define read_stdin(buf, n) ::read(0, (buf), (n))
#endif

using namespace structframe;

// The harness only exchanges system messages: no application message is known.
static MessageInfo no_app_messages(uint16_t) { return MessageInfo(); }

static bool write_frame(void*, const uint8_t* data, size_t len) {
  return std::fwrite(data, 1, len, stdout) == len && std::fflush(stdout) == 0;
}

static void event(const char* fmt, ...) {
  char buf[256];
  va_list ap;
  va_start(ap, fmt);
  std::vsnprintf(buf, sizeof(buf), fmt, ap);
  va_end(ap);
  std::fprintf(stderr, "%s\n", buf);
  std::fflush(stderr);
}

int main(int argc, char** argv) {
  if (argc < 4) {
    std::fprintf(stderr, "usage: sf_node_harness <sys> <comp> <interval_ms> [k]\n");
    return 64;
  }
#ifdef _WIN32
  _setmode(_fileno(stdin), _O_BINARY);
  _setmode(_fileno(stdout), _O_BINARY);
#else
  std::signal(SIGPIPE, SIG_IGN);  // a closed pipe makes write() fail instead of killing us
#endif

  NodeCallbacks cb;
  cb.write = write_frame;
  cb.on_peer_up = [](void*, const Peer& p) { event("event peer_up %u %u", p.sys_id, p.comp_id); };
  cb.on_peer_down = [](void*, const Peer& p) { event("event peer_down %u %u", p.sys_id, p.comp_id); };
  cb.on_restart = [](void*, const Peer& p) {
    event("event restart %u %u %" PRIu32 " %" PRIu32, p.sys_id, p.comp_id, p.counter, p.uptime_ms);
  };
  cb.on_state_change = [](void*, const Peer& p, uint8_t old) {
    event("event state_change %u %u %u %u", p.sys_id, p.comp_id, old, p.state);
  };
  cb.on_schema_mismatch = [](void*, const Peer& p, uint32_t h) {
    event("event schema_mismatch %u %u 0x%08" PRIx32, p.sys_id, p.comp_id, h);
  };

  HeartbeatConfig hb;
  hb.enabled = true;
  hb.interval_ms = static_cast<uint16_t>(std::atoi(argv[3]));
  hb.timeout_factor = argc > 4 ? static_cast<uint32_t>(std::atoi(argv[4])) : 3;
  SystemNode<ProfileNetworkConfig, 16, 2048> node(no_app_messages, cb, static_cast<uint8_t>(std::atoi(argv[1])),
                                                  static_cast<uint8_t>(std::atoi(argv[2])), 0, hb);
  node.state = sf_system::NodeState::Active;

  std::mutex lock;
  std::atomic<bool> done{false};
  const auto start = std::chrono::steady_clock::now();
  auto now_ms = [&start] {
    auto ms = std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - start);
    return static_cast<uint32_t>(static_cast<uint64_t>(ms.count()));
  };

  using NodeT = decltype(node);
  struct Clock {
    std::chrono::steady_clock::time_point start;
    static uint64_t us(void* c) {
      auto d = std::chrono::steady_clock::now() - static_cast<Clock*>(c)->start;
      return static_cast<uint64_t>(std::chrono::duration_cast<std::chrono::microseconds>(d).count());
    }
  } clock{start};  // the probe's and runner's microsecond clock

  const int nmode = argc - 5;
  const std::string mode = nmode > 0 ? argv[5] : "";
  auto arg = [&](int i) { return std::atoi(argv[5 + i]); };

  auto target_up = [&node](uint8_t s, uint8_t c) {
    const Peer* p = node.find_peer(s, c);
    return p != nullptr && p->up;
  };
  auto step = [&](int ms = 2) {
    {
      std::lock_guard<std::mutex> guard(lock);
      node.poll(now_ms());
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(ms));
  };
  // Poll until cond() (checked under the lock) holds or timeout_ms elapses.
  auto wait = [&](auto&& cond, int timeout_ms) {
    const auto end = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    while (!done && std::chrono::steady_clock::now() < end) {
      {
        std::lock_guard<std::mutex> guard(lock);
        if (cond()) return true;
      }
      step();
    }
    return false;
  };
  auto never = [] { return false; };

  std::optional<LinkTestResponder<NodeT>> responder;
  if (nmode <= 0) responder.emplace(node);

  std::thread reader([&] {
    uint8_t buf[4096];
    for (;;) {
      auto n = read_stdin(buf, sizeof(buf));
      if (n <= 0) break;
      std::lock_guard<std::mutex> guard(lock);
      node.feed(buf, static_cast<size_t>(n), now_ms());
    }
    done = true;
  });

  event("ready");

  if (mode == "latency") {
    const int count = arg(1);
    const auto tsys = static_cast<uint8_t>(arg(2)), tcomp = static_cast<uint8_t>(arg(3));
    const size_t padding = nmode > 4 ? static_cast<size_t>(arg(4)) : 0;
    std::optional<LatencyProbe<NodeT>> probe;
    {
      std::lock_guard<std::mutex> guard(lock);
      probe.emplace(node, &Clock::us, &clock, tsys, tcomp, padding, 400000);
    }
    if (!wait([&] { return target_up(tsys, tcomp); }, 10000)) {
      event("error target not up");
      std::_Exit(2);
    }
    for (int i = 0; i < count; i++) {
      {
        std::lock_guard<std::mutex> guard(lock);
        probe->send();
      }
      wait(never, 10);
    }
    wait([&] { return probe->outstanding() == 0; }, 500);
    LatencyReport r;
    {
      std::lock_guard<std::mutex> guard(lock);
      probe->expire();
      r = probe->report();
    }
    event("latency %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu64 " %" PRIu64 " %.3f %" PRIu64 " %" PRIu64
          " %" PRIu64 " %.3f",
          r.sent, r.received, r.lost, r.late, r.min_us, r.max_us, r.mean_us, r.p50_us, r.p95_us, r.p99_us,
          r.jitter_us);
    std::fflush(stdout);
    std::_Exit(0);  // the reader thread still blocks in read()
  }

  if (mode == "linktest") {
    const auto lmode = static_cast<uint8_t>(arg(1));
    const auto frames = static_cast<uint32_t>(arg(2));
    const auto payload = static_cast<uint16_t>(arg(3));
    const auto tsys = static_cast<uint8_t>(arg(4)), tcomp = static_cast<uint8_t>(arg(5));
    std::optional<LinkTestRunner<NodeT>> runner;
    {
      std::lock_guard<std::mutex> guard(lock);
      runner.emplace(node, &Clock::us, &clock, tsys, tcomp);
    }
    if (!wait([&] { return target_up(tsys, tcomp); }, 10000)) {
      event("error target not up");
      std::_Exit(2);
    }
    {
      std::lock_guard<std::mutex> guard(lock);
      runner->start(lmode, 1, 0xC0FFEE, payload, frames);
    }
    if (!wait([&] { return runner->state() != LinkTestState::Starting; }, 2000)) {
      event("error no ack");
      std::_Exit(2);
    }
    wait([&] { return runner->state() != LinkTestState::Running || runner->sending_done(); }, 30000);
    if (lmode != static_cast<uint8_t>(sf_system::LinkTestMode::Uplink)) {
      // DOWNLINK/ECHO: give the last frames time to arrive.
      wait([&] { return runner->counter() != nullptr && runner->counter()->received >= frames; }, 5000);
    }
    wait(never, 300);
    {
      std::lock_guard<std::mutex> guard(lock);
      runner->stop();
    }
    wait([&] { return runner->state() == LinkTestState::Done || runner->state() == LinkTestState::Failed; }, 2000);
    std::lock_guard<std::mutex> guard(lock);
    const char* state = LinkTestState_to_string(runner->state());
    if (!runner->has_result() || !runner->result().has_report) {
      event("event linktest_done %s %u", state, runner->status());
    } else {
      const LinkTestResult& res = runner->result();
      const sf_system::LinkTestReport& r = res.report;
      event("event linktest_done %s %u %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu64
            " %" PRIu32 " %" PRIu32 " %" PRIu32,
            state, res.status, static_cast<uint32_t>(r.frames_received), static_cast<uint32_t>(r.frames_corrupted),
            static_cast<uint32_t>(r.frames_lost), static_cast<uint32_t>(r.frames_duplicate),
            static_cast<uint32_t>(r.frames_reordered), static_cast<uint64_t>(r.bytes_received),
            static_cast<uint32_t>(r.first_to_last_us), static_cast<uint32_t>(r.crc_failures),
            static_cast<uint32_t>(r.sync_recoveries));
    }
    std::fflush(stdout);
    std::_Exit(0);
  }

  while (!done) step();
  reader.join();
  return 0;
}
