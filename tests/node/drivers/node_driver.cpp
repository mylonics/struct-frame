// C++ node driver: replays a node script from stdin and prints the transcript.
//
// The script and transcript formats are specified in tests/node/README.md; every language's
// driver must print the same transcript for the same script (tests/test_node_cross_lang.py).
// Mirrors node_driver.py; the message table matches tests/fuzz/corpus.py.
#include <cinttypes>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <iterator>
#include <map>
#include <optional>
#include <sstream>
#include <string>
#include <vector>

#include "sf_latency.hpp"
#include "sf_link_test.hpp"
#include "sf_node.hpp"

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#endif

using namespace structframe;

// Application messages: id -> (size, magic1, magic2), as in tests/fuzz/corpus.py.
static MessageInfo get_info(uint16_t id) {
  switch (id) {
    case 1: return MessageInfo(8, 11, 22);
    case 2: return MessageInfo(32, 33, 44);
    case 3: return MessageInfo(100, 55, 66);
    case 4: return MessageInfo(1, 77, 88);
    case 5: return MessageInfo(200, 99, 111);
    default: return MessageInfo();
  }
}

template <uint16_t Id, size_t Size, uint8_t M1, uint8_t M2>
struct App : MessageBase<App<Id, Size, M1, M2>, Id, Size, M1, M2> {
  uint8_t bytes[Size];
};
using App1 = App<1, 8, 11, 22>;
using App2 = App<2, 32, 33, 44>;
using App3 = App<3, 100, 55, 66>;
using App4 = App<4, 1, 77, 88>;
using App5 = App<5, 200, 99, 111>;

static std::string out;

static void line(const char* fmt, ...) {
  char buf[512];
  va_list ap;
  va_start(ap, fmt);
  std::vsnprintf(buf, sizeof(buf), fmt, ap);
  va_end(ap);
  out += buf;
  out += '\n';
}

static void append_hex(std::string& s, const uint8_t* d, size_t n) {
  static const char* digits = "0123456789abcdef";
  for (size_t i = 0; i < n; i++) {
    s += digits[d[i] >> 4];
    s += digits[d[i] & 0xF];
  }
}

static int hex_nibble(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

static std::vector<uint8_t> parse_hex(const std::string& s) {
  std::vector<uint8_t> v;
  if (s.size() % 2) {
    std::fprintf(stderr, "odd-length hex %s\n", s.c_str());
    std::exit(2);
  }
  for (size_t i = 0; i < s.size(); i += 2) {
    int hi = hex_nibble(s[i]), lo = hex_nibble(s[i + 1]);
    if (hi < 0 || lo < 0) {
      std::fprintf(stderr, "bad hex %s\n", s.c_str());
      std::exit(2);
    }
    v.push_back(static_cast<uint8_t>(hi << 4 | lo));
  }
  return v;
}

// Decimal or 0x hex, as Python's int(text, 0) for the scripts' numbers.
static uint64_t num(const std::string& s) {
  bool hex = s.size() > 2 && s[0] == '0' && (s[1] == 'x' || s[1] == 'X');
  return std::strtoull(s.c_str() + (hex ? 2 : 0), nullptr, hex ? 16 : 10);
}

static std::map<std::string, uint64_t> kv(const std::vector<std::string>& words) {
  std::map<std::string, uint64_t> m;
  for (size_t i = 1; i < words.size(); i++) {
    size_t eq = words[i].find('=');
    m[words[i].substr(0, eq)] = num(words[i].substr(eq + 1));
  }
  return m;
}

static uint64_t get(const std::map<std::string, uint64_t>& m, const char* key, uint64_t dflt) {
  auto it = m.find(key);
  return it == m.end() ? dflt : it->second;
}

static int fail_writes = 0;
static uint64_t clock_now_us = 0;
static uint64_t clock_us(void*) { return clock_now_us; }

static void print_latency(const LatencyReport& r) {
  line("latency %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu64 " %" PRIu64 " %.3f %" PRIu64 " %" PRIu64
       " %" PRIu64 " %.3f",
       r.sent, r.received, r.lost, r.late, r.min_us, r.max_us, r.mean_us, r.p50_us, r.p95_us, r.p99_us, r.jitter_us);
}

static void print_done(const char* state, const LinkTestResult& res) {
  if (!res.has_report) {
    line("event linktest_done %s %u", state, res.status);
    return;
  }
  const sf_system::LinkTestReport& r = res.report;
  line("event linktest_done %s %u %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu64 " %" PRIu32
       " %" PRIu32 " %" PRIu32,
       state, res.status, static_cast<uint32_t>(r.frames_received), static_cast<uint32_t>(r.frames_corrupted),
       static_cast<uint32_t>(r.frames_lost), static_cast<uint32_t>(r.frames_duplicate),
       static_cast<uint32_t>(r.frames_reordered), static_cast<uint64_t>(r.bytes_received),
       static_cast<uint32_t>(r.first_to_last_us), static_cast<uint32_t>(r.crc_failures),
       static_cast<uint32_t>(r.sync_recoveries));
}

static bool write_cb(void*, const uint8_t* data, size_t len) {
  std::string s = fail_writes > 0 ? "blocked " : "tx ";
  append_hex(s, data, len);
  out += s + '\n';
  if (fail_writes > 0) {
    fail_writes--;
    return false;
  }
  return true;
}

static void on_peer_up(void*, const Peer& p) { line("event peer_up %u %u", p.sys_id, p.comp_id); }
static void on_peer_down(void*, const Peer& p) { line("event peer_down %u %u", p.sys_id, p.comp_id); }
static void on_restart(void*, const Peer& p) {
  line("event restart %u %u %" PRIu32 " %" PRIu32, p.sys_id, p.comp_id, p.counter, p.uptime_ms);
}
static void on_state_change(void*, const Peer& p, uint8_t old) {
  line("event state_change %u %u %u %u", p.sys_id, p.comp_id, old, p.state);
}
static void on_schema_mismatch(void*, const Peer& p, uint32_t h) {
  line("event schema_mismatch %u %u 0x%08" PRIx32, p.sys_id, p.comp_id, h);
}
static void on_link_stats(void*, const Peer& p, const sf_system::LinkStats& s) {
  line("event link_stats %u %u %" PRIu64 " %" PRIu64 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32
       " %" PRIu32,
       p.sys_id, p.comp_id, static_cast<uint64_t>(s.rx_bytes), static_cast<uint64_t>(s.tx_bytes),
       static_cast<uint32_t>(s.rx_frames), static_cast<uint32_t>(s.tx_frames), static_cast<uint32_t>(s.crc_failures),
       static_cast<uint32_t>(s.sync_recoveries), static_cast<uint32_t>(s.seq_gaps),
       static_cast<uint32_t>(s.len_errors));
}

template <typename T>
static void send_app(auto& node, const std::vector<uint8_t>& payload) {
  T msg{};
  std::memcpy(msg.bytes, payload.data(), payload.size() < sizeof(msg.bytes) ? payload.size() : sizeof(msg.bytes));
  node.send(msg);
}

using Script = std::vector<std::vector<std::string>>;

template <typename Config>
static void run(const Script& script, size_t first, const std::map<std::string, uint64_t>& node_args,
                const std::map<std::string, uint64_t>& hb_args) {
  NodeCallbacks cb;
  cb.write = write_cb;
  cb.on_peer_up = on_peer_up;
  cb.on_peer_down = on_peer_down;
  cb.on_restart = on_restart;
  cb.on_state_change = on_state_change;
  cb.on_schema_mismatch = on_schema_mismatch;
  cb.on_link_stats = on_link_stats;
  HeartbeatConfig hb;
  hb.enabled = hb_args.empty() ? false : get(hb_args, "enabled", 1) != 0;
  hb.interval_ms = static_cast<uint16_t>(get(hb_args, "interval", 1000));
  hb.node_type = static_cast<uint8_t>(get(hb_args, "node_type", 0));
  hb.stats_every = static_cast<uint32_t>(get(hb_args, "stats_every", 0));
  hb.timeout_factor = static_cast<uint32_t>(get(hb_args, "k", 3));
  SystemNode<Config, 16, 2048> node(get_info, cb, static_cast<uint8_t>(get(node_args, "sys", 0)),
                                    static_cast<uint8_t>(get(node_args, "comp", 0)),
                                    static_cast<uint32_t>(get(node_args, "wire_hash", 0)), hb);
  node.max_peers = get(hb_args, "max_peers", 16);
  using NodeT = decltype(node);
  std::optional<LatencyProbe<NodeT>> probe;
  std::optional<LinkTestResponder<NodeT>> responder;
  std::optional<LinkTestRunner<NodeT>> runner;

  for (size_t i = first; i < script.size(); i++) {
    const auto& w = script[i];
    const std::string& cmd = w[0];
    if (cmd == "state") {
      node.state = static_cast<sf_system::NodeState>(num(w.at(1)));
    } else if (cmd == "feed") {
      std::string hex;
      for (size_t j = 2; j < w.size(); j++) hex += w[j];
      std::vector<uint8_t> data = parse_hex(hex);
      node.feed(data.data(), data.size(), static_cast<uint32_t>(num(w.at(1))), [](const FrameMsgInfo& f) {
        std::string s = "app " + std::to_string(f.msg_id) + " ";
        append_hex(s, f.msg_data, f.msg_len);
        out += s + '\n';
      });
    } else if (cmd == "poll") {
      node.poll(static_cast<uint32_t>(num(w.at(1))));
    } else if (cmd == "writefail") {
      fail_writes = static_cast<int>(num(w.at(1)));
    } else if (cmd == "send") {
      std::vector<uint8_t> payload = parse_hex(w.at(2));
      switch (num(w.at(1))) {
        case 1: send_app<App1>(node, payload); break;
        case 2: send_app<App2>(node, payload); break;
        case 3: send_app<App3>(node, payload); break;
        case 4: send_app<App4>(node, payload); break;
        case 5: send_app<App5>(node, payload); break;
        default: std::fprintf(stderr, "unknown message %s\n", w[1].c_str()); std::exit(2);
      }
    } else if (cmd == "clock_us") {
      clock_now_us = num(w.at(1));
    } else if (cmd == "pingresp") {
      node.respond_to_ping = num(w.at(1)) != 0;
    } else if (cmd == "probe") {
      auto a = kv(w);
      probe.reset();
      probe.emplace(node, clock_us, nullptr, static_cast<uint8_t>(get(a, "target_sys", 0)),
                    static_cast<uint8_t>(get(a, "target_comp", 0)), static_cast<size_t>(get(a, "padding", 0)),
                    get(a, "timeout_us", 1000000));
      if (!probe->ok()) {
        std::fprintf(stderr, "padding exceeds the Ping tail limit\n");
        std::exit(2);
      }
      probe->on_pong = [](void*, uint32_t seq, uint64_t rtt) { line("event pong %" PRIu32 " %" PRIu64, seq, rtt); };
    } else if (cmd == "ping") {
      probe.value().send();
    } else if (cmd == "expire") {
      probe.value().expire();
    } else if (cmd == "latency") {
      print_latency(probe.value().report());
    } else if (cmd == "linktest_responder") {
      responder.reset();
      responder.emplace(node);
    } else if (cmd == "runner") {
      auto a = kv(w);
      runner.reset();
      runner.emplace(node, clock_us, nullptr, static_cast<uint8_t>(get(a, "target_sys", 0)),
                     static_cast<uint8_t>(get(a, "target_comp", 0)));
      runner->callbacks.ctx = &*runner;
      runner->callbacks.on_ack = [](void*, uint8_t status, uint16_t max_tail) {
        line("event linktest_ack %u %u", status, max_tail);
      };
      runner->callbacks.on_done = [](void* c, const LinkTestResult& res) {
        print_done(LinkTestState_to_string(static_cast<LinkTestRunner<NodeT>*>(c)->state()), res);
      };
    } else if (cmd == "linktest_start") {
      auto a = kv(w);
      runner.value().start(static_cast<uint8_t>(get(a, "mode", 0)), static_cast<uint8_t>(get(a, "test_id", 1)),
                           static_cast<uint32_t>(get(a, "seed", 1)), static_cast<uint16_t>(get(a, "payload_size", 64)),
                           static_cast<uint32_t>(get(a, "frame_count", 0)),
                           static_cast<uint32_t>(get(a, "duration_ms", 0)),
                           static_cast<uint16_t>(get(a, "rate_hz", 0)));
    } else if (cmd == "linktest_stop") {
      runner.value().stop();
    } else if (cmd == "prbs") {
      const uint32_t n = static_cast<uint32_t>(num(w.at(4)));
      std::vector<uint8_t> buf(n);
      prbs(static_cast<uint32_t>(num(w.at(1))), static_cast<uint8_t>(num(w.at(2))), static_cast<uint32_t>(num(w.at(3))),
           buf.data(), n);
      std::string s = "prbs ";
      append_hex(s, buf.data(), n);
      out += s + '\n';
    } else if (cmd == "peers") {
      for (size_t j = 0; j < node.peer_count(); j++) {
        const Peer& p = node.peers()[j];
        line("peer %u %u %d %" PRIu32 " %" PRIu32 " %u %u 0x%08" PRIx32 " %u %u %" PRIu32 " %" PRIu32, p.sys_id,
             p.comp_id, p.up ? 1 : 0, p.counter, p.uptime_ms, p.interval_ms, p.state, p.wire_hash, p.node_type,
             p.flags, p.lost, p.last_ms);
      }
    } else {
      std::fprintf(stderr, "unknown command '%s'\n", cmd.c_str());
      std::exit(2);
    }
  }
  const NodeDiagnostics d = node.diagnostics();
  line("diag %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu64 " %" PRIu32 " %" PRIu64
       " %" PRIu32,
       d.cnt_crc_failures, d.cnt_len_errors, d.cnt_seq_gaps, d.cnt_system_frames, d.cnt_system_rejected, d.rx_frames,
       d.rx_bytes, d.tx_frames, d.tx_bytes, d.peers_dropped);
}

int main() {
#ifdef _WIN32
  _setmode(_fileno(stdout), _O_BINARY);  // "\n" line endings
#endif
  std::string text((std::istreambuf_iterator<char>(std::cin)), std::istreambuf_iterator<char>());
  Script script;
  std::istringstream lines(text);
  std::string raw;
  while (std::getline(lines, raw)) {
    std::istringstream words(raw.substr(0, raw.find('#')));
    std::vector<std::string> w{std::istream_iterator<std::string>(words), std::istream_iterator<std::string>()};
    if (!w.empty()) script.push_back(w);
  }

  // profile, node and heartbeat configure the node; it is created at the first other command.
  std::string profile = "standard";
  std::map<std::string, uint64_t> node_args, hb_args;
  size_t first = 0;
  for (; first < script.size(); first++) {
    const auto& w = script[first];
    if (w[0] == "profile") profile = w.at(1);
    else if (w[0] == "node") node_args = kv(w);
    else if (w[0] == "heartbeat") hb_args = kv(w);
    else break;
  }
  for (size_t i = first; i < script.size(); i++) {
    const std::string& c = script[i][0];
    if (c == "profile" || c == "node" || c == "heartbeat") {
      std::fprintf(stderr, "%s after the node was created\n", c.c_str());
      return 2;
    }
  }

  if (profile == "standard") run<ProfileStandardConfig>(script, first, node_args, hb_args);
  else if (profile == "sensor") run<ProfileSensorConfig>(script, first, node_args, hb_args);
  else if (profile == "ipc") run<ProfileIPCConfig>(script, first, node_args, hb_args);
  else if (profile == "bulk") run<ProfileBulkConfig>(script, first, node_args, hb_args);
  else if (profile == "network") run<ProfileNetworkConfig>(script, first, node_args, hb_args);
  else {
    std::fprintf(stderr, "unknown profile %s\n", profile.c_str());
    return 2;
  }
  std::fwrite(out.data(), 1, out.size(), stdout);
  return 0;
}
