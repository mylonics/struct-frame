// C++ node harness: sf_node_harness <sys> <comp> <interval_ms> [k]
//
// Runs a SystemNode on the Network profile with heartbeats enabled over binary stdin/stdout,
// using the real monotonic clock, and prints its events on stderr (one line each, the node
// driver's "event ..." format, tests/node/README.md). Used by tests/harness/relay.py; mirrors
// tests/harness/py/sf_node_harness.py.
#include <atomic>
#include <chrono>
#include <cinttypes>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <thread>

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
  while (!done) {
    {
      std::lock_guard<std::mutex> guard(lock);
      node.poll(now_ms());
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(2));
  }
  reader.join();
  return 0;
}
