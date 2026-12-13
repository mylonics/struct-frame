#!/usr/bin/env python3
"""The C++ SDK on an AccumulatingReader, and C++ SDKs that own a SystemNode (plan 6.8).

Two SDKs wired back to back over an in-memory transport (no asio) exchange heartbeats, see each
other come up, still dispatch application messages, number application frames and heartbeats
from one sequence counter, and reassemble frames split across reads. An SDK without a node keeps
its old behaviour (sequence 0 unless given explicitly) and now reports reader diagnostics.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
BOILERPLATE = REPO / "src" / "struct_frame" / "boilerplate" / "cpp"

SOURCE = r"""
#include <cstdio>
#include <cstring>
#include <vector>

#include "struct_frame_sdk/struct_frame_sdk.hpp"

using namespace structframe;
using namespace structframe::sdk;

static int failures = 0;
#define CHECK(cond)                                                \
  do {                                                             \
    if (!(cond)) {                                                 \
      std::printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
      failures++;                                                  \
    }                                                              \
  } while (0)

// An application message (id 7, 4 bytes).
struct Reading : MessageBase<Reading, 7, 4, 12, 34> {
  uint32_t value;
  size_t deserialize(const uint8_t* buf, size_t len) {
    *this = Reading{};
    std::memcpy(&value, buf, len < 4 ? len : 4);
    return 4;
  }
};

static MessageInfo get_info(uint16_t id) { return id == 7 ? MessageInfo(4, 12, 34) : MessageInfo(); }

// In-memory transport: Send() appends to an outbox; Deliver() hands bytes to the SDK.
class Loop : public BaseTransport {
 public:
  std::vector<uint8_t> outbox;
  std::vector<std::vector<uint8_t>> frames;  // one entry per Send()
  bool refuse = false;
  size_t Send(const uint8_t* data, size_t len) {
    if (refuse) return 0;
    outbox.insert(outbox.end(), data, data + len);
    frames.emplace_back(data, data + len);
    return len;
  }
  void Deliver(const uint8_t* data, size_t len) { HandleData(data, len); }
};

// Move everything `from` sent to `to`, in chunks of `chunk` bytes (frames split across reads).
static void pump(Loop& from, Loop& to, size_t chunk) {
  std::vector<uint8_t> bytes;
  bytes.swap(from.outbox);
  for (size_t i = 0; i < bytes.size(); i += chunk) to.Deliver(bytes.data() + i, bytes.size() - i < chunk ? bytes.size() - i : chunk);
}

static uint8_t seq_of(const std::vector<uint8_t>& frame) { return frame[2]; }  // Network: 2 start bytes, then SEQ

using NodeSdk = StructFrameSdkT<ProfileNetworkConfig, 1024, 8, 256, 64, Loop, 4>;
using PlainSdk = StructFrameSdkT<ProfileNetworkConfig, 1024, 8, 256, 64, Loop>;

static uint32_t clock_b = 0;  // b's clock (SetClock); a's Feed() uses its last Poll() time

struct Seen {
  int ups = 0, downs = 0, readings = 0, last_sys = -1;
  uint32_t last_value = 0;
};

static void test_nodes() {
  Loop ta, tb;
  SdkNodeConfig ca, cb;
  ca.sys_id = 1; ca.comp_id = 1; ca.heartbeat.enabled = true; ca.heartbeat.interval_ms = 100;
  cb.sys_id = 2; cb.comp_id = 1; cb.heartbeat.enabled = true; cb.heartbeat.interval_ms = 100;
  NodeSdk a(&ta, get_info, ca), b(&tb, get_info, cb);
  Seen sa, sb;
  NodeCallbacks ea, eb;
  ea.ctx = &sa;
  ea.on_peer_up = [](void* c, const Peer& p) { static_cast<Seen*>(c)->ups++; static_cast<Seen*>(c)->last_sys = p.sys_id; };
  ea.on_peer_down = [](void* c, const Peer&) { static_cast<Seen*>(c)->downs++; };
  eb = ea;
  eb.ctx = &sb;
  a.SetNodeEvents(ea);
  b.SetNodeEvents(eb);
  b.SetClock([](void*) { return clock_b; });
  auto sub = b.subscribe<Reading>(Reading::MSG_ID, [&sb](const Reading& r, uint16_t) {
    sb.readings++;
    sb.last_value = r.value;
  });
  int frame_infos = 0;
  auto all = b.subscribeFrameInfo([&frame_infos](const FrameMsgInfo& f) { frame_infos += f.valid ? 1 : 0; });

  // Heartbeats flow both ways; bytes arrive 3 at a time, so every frame is split across reads.
  a.Poll(0);
  b.Poll(0);
  pump(ta, tb, 3);
  pump(tb, ta, 3);
  CHECK(sa.ups == 1 && sa.last_sys == 2);
  CHECK(sb.ups == 1 && sb.last_sys == 1);
  CHECK(a.Node().peer_count() == 1 && a.Node().peers()[0].up);
  CHECK(frame_infos == 0);  // heartbeats never reach application subscribers

  // An application message still dispatches, and takes the node's next sequence number.
  Reading r{};
  r.value = 0xA1B2C3D4u;
  SendResult res = a.Send(r);
  CHECK(res.success && res.bytes_written == res.attempted_bytes && res.attempted_bytes == ProfileNetworkConfig::overhead + 4);
  CHECK(a.SendRaw(Reading::MSG_ID, reinterpret_cast<const uint8_t*>(&r.value), 4).success);
  a.Poll(100);
  clock_b = 100;
  pump(ta, tb, 1);
  CHECK(sb.readings == 2 && sb.last_value == 0xA1B2C3D4u);
  CHECK(frame_infos == 2);
  CHECK(ta.frames.size() == 4);
  for (size_t i = 0; i < ta.frames.size(); i++) CHECK(seq_of(ta.frames[i]) == i);
  CHECK(ta.frames[1][3] == 1 && ta.frames[1][4] == 1);  // the node's sys/comp ids

  // Explicit header fields bypass the node's counter.
  CHECK(a.Send(r, 77, 9, 8).success);
  CHECK(seq_of(ta.frames.back()) == 77 && ta.frames.back()[3] == 9 && ta.frames.back()[4] == 8);
  CHECK(a.Node().tx_seq() == 4);
  pump(ta, tb, 64);  // seq 77 after 3: one gap

  // A refused write uses no sequence number; the transport's short write is reported.
  ta.refuse = true;
  res = a.Send(r);
  CHECK(!res.success && res.error == SendError::PartialWrite && res.bytes_written == 0);
  CHECK(a.Node().tx_seq() == 4);
  ta.refuse = false;

  auto d = b.Diagnostics();
  CHECK(d.cnt_crc_failures == 0 && d.cnt_system_frames == 2 && d.cnt_valid_frames == 5);
  CHECK(d.rx_frames == 5 && d.cnt_seq_gaps == 1);
  CHECK(a.Diagnostics().tx_frames == 4);

  // Silence: b's poll marks a down (k = 3 x 100 ms after it was last heard at t=100).
  b.Poll(400);
  CHECK(sb.downs == 0);
  b.Poll(401);
  CHECK(sb.downs == 1);
  pump(tb, ta, 64);
}

static void test_plain() {
  Loop t, rx;
  PlainSdk a(&t, get_info), b(&rx, get_info);
  int readings = 0, infos = 0, invalid = 0;
  auto sub = b.subscribe<Reading>(Reading::MSG_ID, [&readings](const Reading&, uint16_t) { readings++; });
  auto all = b.subscribeFrameInfo([&](const FrameMsgInfo& f) { infos++; invalid += f.valid ? 0 : 1; });
  Reading r{};
  r.value = 5;
  CHECK(a.Send(r).success);
  CHECK(a.Send(r).success);
  CHECK(seq_of(t.frames[0]) == 0 && seq_of(t.frames[1]) == 0);  // unchanged: no node, sequence 0
  CHECK(a.Send(r, 3, 4, 5).success);
  CHECK(seq_of(t.frames[2]) == 3 && t.frames[2][3] == 4 && t.frames[2][4] == 5);
  a.Poll(10);  // no node: nothing happens
  CHECK(t.frames.size() == 3);

  // A system message is hidden from application subscribers (and counted) without a node.
  uint8_t sys[64];
  sf_system::Heartbeat hb{};
  size_t n = system_frames::encode<ProfileNetworkConfig>(sys, sizeof(sys), hb, nullptr, 0, 1, 2, 3);
  t.outbox.insert(t.outbox.end(), sys, sys + n);
  // A corrupted frame reaches frame-info subscribers as invalid, as before.
  std::vector<uint8_t> bad = t.frames[0];
  bad.back() ^= 0xFF;
  t.outbox.insert(t.outbox.end(), bad.begin(), bad.end());
  pump(t, rx, 5);
  CHECK(readings == 3 && infos == 4 && invalid == 1);
  ParserDiagnostics d = b.Diagnostics();
  CHECK(d.cnt_valid_frames == 4 && d.cnt_system_frames == 1 && d.cnt_crc_failures == 1);
}

// cnt_valid_frames in stream mode (push_byte), with system messages hidden.
static void test_push_byte_counts() {
  ProfileNetworkAccumulatingReader reader(get_info);
  uint8_t buf[128];
  Reading r{};
  size_t n = FrameEncoderWithCrc<ProfileNetworkConfig>::encode(buf, sizeof(buf), r);
  sf_system::Heartbeat hb{};
  n += system_frames::encode<ProfileNetworkConfig>(buf + n, sizeof(buf) - n, hb, nullptr, 0, 1);
  int got = 0;
  for (size_t i = 0; i < n; i++) got += reader.push_byte(buf[i]).valid ? 1 : 0;
  CHECK(got == 1 && reader.diagnostics().cnt_valid_frames == 2 && reader.diagnostics().cnt_system_frames == 1);
}

int main() {
  test_nodes();
  test_plain();
  test_push_byte_counts();
  if (failures == 0) std::printf("ok\n");
  return failures == 0 ? 0 : 1;
}
"""


def _cxx() -> str:
    cxx = os.environ.get("CXX", "g++")
    if not shutil.which(cxx):
        pytest.skip(f"{cxx} not found")
    return cxx


@pytest.mark.parametrize("sanitize", [False, True], ids=["plain", "asan"])
def test_cpp_sdk_with_node(tmp_path, sanitize):
    cxx = _cxx()
    src = tmp_path / "sdk_node.cpp"
    src.write_text(SOURCE, encoding="utf-8")
    exe = tmp_path / ("sdk_node.exe" if os.name == "nt" else "sdk_node")
    flags = ["-std=c++20", "-Wall", "-Wextra"]
    if sanitize:
        if os.name == "nt":
            pytest.skip("sanitizers not used on Windows")
        flags += ["-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    build = subprocess.run([cxx, *flags, f"-I{BOILERPLATE}", str(src), "-o", str(exe)],
                           capture_output=True, text=True)
    if sanitize and build.returncode != 0 and "sanitize" in build.stderr:
        pytest.skip("sanitizers unavailable")
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and run.stdout.strip() == "ok", run.stdout + run.stderr


def test_cpp_sdk_compiles_without_system_frames(tmp_path):
    """SF_DISABLE_SYSTEM_FRAMES: the SDK without a node still builds (the node needs them)."""
    cxx = _cxx()
    src = tmp_path / "off.cpp"
    src.write_text('#include "struct_frame_sdk/struct_frame_sdk.hpp"\n'
                   "using Sdk = structframe::sdk::StructFrameSdkT<structframe::ProfileNetworkConfig>;\n"
                   "static structframe::MessageInfo info(uint16_t) { return {}; }\n"
                   "int main() { structframe::sdk::BaseTransport t; Sdk sdk(&t, info);\n"
                   "  uint8_t b[4] = {0x90, 0x78, 0, 0}; sdk.Feed(b, 4); sdk.Poll(0);\n"
                   "  return static_cast<int>(sdk.Diagnostics().cnt_valid_frames); }\n", encoding="utf-8")
    exe = tmp_path / ("off.exe" if os.name == "nt" else "off")
    build = subprocess.run([cxx, "-std=c++20", "-Wall", "-Wextra", "-DSF_DISABLE_SYSTEM_FRAMES", f"-I{BOILERPLATE}",
                            str(src), "-o", str(exe)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    assert subprocess.run([str(exe)], timeout=60).returncode == 0
