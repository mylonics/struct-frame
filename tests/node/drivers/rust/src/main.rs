// Rust node driver: replays a node script from stdin and prints the transcript.
//
// The script and transcript formats are specified in tests/node/README.md; every language's
// driver must print the same transcript for the same script (tests/test_node_cross_lang.py).

use std::io::{Read, Write};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use struct_frame_sdk as sf;
use struct_frame_sdk::frame_base::{FrameMsgInfo, MessageInfo, StructFrameMessage};
use struct_frame_sdk::frame_profiles::ProfileConfig;
use struct_frame_sdk::latency::{LatencyProbe, LatencyProbeConfig};
use struct_frame_sdk::link_test::{prbs, LinkTestParams, LinkTestResponder, LinkTestRunner, RunnerState};
use struct_frame_sdk::sf_system::LinkStats;
use struct_frame_sdk::system_node::{HeartbeatConfig, NodeConfig, NodeIo, Peer, SystemNode};

// Application messages: id -> (size, magic1, magic2), as in tests/fuzz/corpus.py.
fn get_info(id: u16) -> Option<MessageInfo> {
    let (size, m1, m2) = match id {
        1 => (8, 11, 22),
        2 => (32, 33, 44),
        3 => (100, 55, 66),
        4 => (1, 77, 88),
        5 => (200, 99, 111),
        _ => return None,
    };
    Some(MessageInfo::new(size, m1, m2))
}

/// An application message of the table above carrying raw payload bytes.
struct App<const ID: u16, const SIZE: usize, const M1: u8, const M2: u8>(Vec<u8>);

impl<const ID: u16, const SIZE: usize, const M1: u8, const M2: u8> StructFrameMessage for App<ID, SIZE, M1, M2> {
    const MSG_ID: u16 = ID;
    const MAX_SIZE: usize = SIZE;
    const MAGIC1: u8 = M1;
    const MAGIC2: u8 = M2;
    const IS_VARIABLE: bool = false;

    fn pack(&self, buf: &mut [u8]) -> usize {
        buf[..self.0.len()].copy_from_slice(&self.0);
        self.0.len()
    }

    fn pack_max_size(&self, buf: &mut [u8]) -> usize {
        buf[..SIZE].fill(0);
        let n = self.0.len().min(SIZE);
        buf[..n].copy_from_slice(&self.0[..n]);
        SIZE
    }

    fn unpack(buf: &[u8]) -> Option<Self> {
        Some(App(buf.to_vec()))
    }
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{:02x}", x)).collect()
}

fn unhex(s: &str) -> Vec<u8> {
    let b = s.as_bytes();
    let nib = |c: u8| match c {
        b'0'..=b'9' => c - b'0',
        b'a'..=b'f' => c - b'a' + 10,
        b'A'..=b'F' => c - b'A' + 10,
        _ => panic!("bad hex digit {:?}", c as char),
    };
    assert!(b.len() & 1 == 0, "odd-length hex");
    b.chunks(2).map(|p| (nib(p[0]) << 4) | nib(p[1])).collect()
}

fn num(s: &str) -> u64 {
    match s.strip_prefix("0x").or_else(|| s.strip_prefix("0X")) {
        Some(h) => u64::from_str_radix(h, 16).expect("bad number"),
        None => s.parse().expect("bad number"),
    }
}

fn kv(words: &[&str]) -> Vec<(String, u64)> {
    words
        .iter()
        .map(|w| {
            let (k, v) = w.split_once('=').expect("key=value");
            (k.to_string(), num(v))
        })
        .collect()
}

fn get(args: &[(String, u64)], key: &str, default: u64) -> u64 {
    args.iter().rev().find(|(k, _)| k == key).map(|(_, v)| *v).unwrap_or(default)
}

/// Transcript lines, shared with the probe's and the runner's callbacks.
type Lines = Arc<Mutex<Vec<String>>>;

fn push(lines: &Lines, line: String) {
    lines.lock().unwrap().push(line);
}

/// The node's link: records writes and events as transcript lines.
struct Transcript {
    out: Lines,
    fail: u64,
}

impl Transcript {
    fn push(&self, line: String) {
        push(&self.out, line);
    }
}

impl NodeIo for Transcript {
    fn write(&mut self, frame: &[u8]) -> bool {
        if self.fail > 0 {
            self.fail -= 1;
            self.push(format!("blocked {}", hex(frame)));
            return false;
        }
        self.push(format!("tx {}", hex(frame)));
        true
    }
    fn on_peer_up(&mut self, p: &Peer) {
        self.push(format!("event peer_up {} {}", p.sys_id, p.comp_id));
    }
    fn on_peer_down(&mut self, p: &Peer) {
        self.push(format!("event peer_down {} {}", p.sys_id, p.comp_id));
    }
    fn on_restart(&mut self, p: &Peer) {
        self.push(format!("event restart {} {} {} {}", p.sys_id, p.comp_id, p.counter, p.uptime_ms));
    }
    fn on_state_change(&mut self, p: &Peer, old: u8) {
        self.push(format!("event state_change {} {} {} {}", p.sys_id, p.comp_id, old, p.state));
    }
    fn on_schema_mismatch(&mut self, p: &Peer, h: u32) {
        self.push(format!("event schema_mismatch {} {} 0x{:08x}", p.sys_id, p.comp_id, h));
    }
    fn on_link_stats(&mut self, p: &Peer, s: &LinkStats) {
        self.push(format!(
            "event link_stats {} {} {} {} {} {} {} {} {} {}",
            p.sys_id, p.comp_id, s.rx_bytes, s.tx_bytes, s.rx_frames, s.tx_frames, s.crc_failures,
            s.sync_recoveries, s.seq_gaps, s.len_errors
        ));
    }
}

fn profile(name: &str) -> ProfileConfig {
    match name {
        "standard" => sf::PROFILE_STANDARD_CONFIG,
        "sensor" => sf::PROFILE_SENSOR_CONFIG,
        "ipc" => sf::PROFILE_IPC_CONFIG,
        "bulk" => sf::PROFILE_BULK_CONFIG,
        "network" => sf::PROFILE_NETWORK_CONFIG,
        _ => panic!("unknown profile {:?}", name),
    }
}

fn build(
    profile_name: &str,
    node_args: &[(String, u64)],
    hb_args: &[(String, u64)],
    lines: &Lines,
) -> SystemNode<Transcript> {
    let settings = NodeConfig {
        sys_id: get(node_args, "sys", 0) as u8,
        comp_id: get(node_args, "comp", 0) as u8,
        wire_hash: get(node_args, "wire_hash", 0) as u32,
        max_peers: get(hb_args, "max_peers", 16) as usize,
        buffer_size: 2048,
        heartbeat: HeartbeatConfig {
            enabled: !hb_args.is_empty() && get(hb_args, "enabled", 1) != 0,
            interval_ms: get(hb_args, "interval", 1000) as u16,
            node_type: get(hb_args, "node_type", 0) as u8,
            stats_every: get(hb_args, "stats_every", 0) as u32,
            timeout_factor: get(hb_args, "k", 3) as u32,
        },
    };
    SystemNode::new(profile(profile_name), get_info, Transcript { out: Arc::clone(lines), fail: 0 }, settings)
}

fn send_app(node: &mut SystemNode<Transcript>, id: u64, payload: Vec<u8>) {
    match id {
        1 => node.send(&App::<1, 8, 11, 22>(payload)),
        2 => node.send(&App::<2, 32, 33, 44>(payload)),
        3 => node.send(&App::<3, 100, 55, 66>(payload)),
        4 => node.send(&App::<4, 1, 77, 88>(payload)),
        5 => node.send(&App::<5, 200, 99, 111>(payload)),
        _ => panic!("unknown message id {}", id),
    };
}

fn print_app(node: &mut SystemNode<Transcript>, frames: Vec<FrameMsgInfo>) {
    for f in frames {
        let line = format!("app {} {}", f.msg_id, hex(&f.msg_data[..f.msg_len]));
        node.io().push(line);
    }
}

/// The `event linktest_done ...` line of a finished session.
fn done_line(state: RunnerState, res: &struct_frame_sdk::link_test::LinkTestResult) -> String {
    match &res.report {
        None => format!("event linktest_done {} {}", state, res.status),
        Some(r) => format!(
            "event linktest_done {} {} {} {} {} {} {} {} {} {} {}",
            state, res.status, r.frames_received, r.frames_corrupted, r.frames_lost, r.frames_duplicate,
            r.frames_reordered, r.bytes_received, r.first_to_last_us, r.crc_failures, r.sync_recoveries
        ),
    }
}

fn main() {
    let mut raw = Vec::new();
    std::io::stdin().read_to_end(&mut raw).expect("read stdin");
    let text = String::from_utf8_lossy(&raw);

    let mut profile_name = String::from("standard");
    let mut node_args = Vec::new();
    let mut hb_args = Vec::new();
    let mut node: Option<SystemNode<Transcript>> = None;
    let lines: Lines = Arc::new(Mutex::new(Vec::new()));
    let clock = Arc::new(AtomicU64::new(0));
    let mut probe: Option<LatencyProbe> = None;
    let mut runner: Option<LinkTestRunner> = None;

    for line in text.lines() {
        let words: Vec<&str> = line.split('#').next().unwrap_or("").split_whitespace().collect();
        let Some((&cmd, args)) = words.split_first() else { continue };
        match cmd {
            "profile" => profile_name = args[0].to_string(),
            "node" => node_args = kv(args),
            "heartbeat" => hb_args = kv(args),
            _ => {
                let n = node.get_or_insert_with(|| build(&profile_name, &node_args, &hb_args, &lines));
                match cmd {
                    "state" => n.state = num(args[0]) as u8,
                    "feed" => {
                        let data = unhex(&args[1..].concat());
                        let frames = n.feed(&data, num(args[0]) as u32);
                        print_app(n, frames);
                    }
                    "poll" => n.poll(num(args[0]) as u32),
                    "writefail" => n.io_mut().fail = num(args[0]),
                    "send" => send_app(n, num(args[0]), unhex(args[1])),
                    "peers" => {
                        let peer_lines: Vec<String> = n
                            .peers()
                            .iter()
                            .map(|p| {
                                format!(
                                    "peer {} {} {} {} {} {} {} 0x{:08x} {} {} {} {}",
                                    p.sys_id, p.comp_id, p.up as u8, p.counter, p.uptime_ms, p.interval_ms,
                                    p.state, p.wire_hash, p.node_type, p.flags, p.lost, p.last_ms
                                )
                            })
                            .collect();
                        lines.lock().unwrap().extend(peer_lines);
                    }
                    "clock_us" => clock.store(num(args[0]), Ordering::SeqCst),
                    "pingresp" => n.respond_to_ping = num(args[0]) != 0,
                    "probe" => {
                        let a = kv(args);
                        let config = LatencyProbeConfig {
                            target: (get(&a, "target_sys", 0) as u8, get(&a, "target_comp", 0) as u8),
                            padding: get(&a, "padding", 0) as usize,
                            timeout_us: get(&a, "timeout_us", 1_000_000),
                        };
                        let c = Arc::clone(&clock);
                        let p = LatencyProbe::new(n, move || c.load(Ordering::SeqCst), config).expect("probe");
                        let out = Arc::clone(&lines);
                        p.set_on_pong(move |seq, rtt| push(&out, format!("event pong {} {}", seq, rtt)));
                        probe = Some(p);
                    }
                    "ping" => {
                        probe.as_ref().expect("no probe").send(n);
                    }
                    "expire" => {
                        probe.as_ref().expect("no probe").expire();
                    }
                    "latency" => {
                        let r = probe.as_ref().expect("no probe").report();
                        push(
                            &lines,
                            format!(
                                "latency {} {} {} {} {} {} {:.3} {} {} {} {:.3}",
                                r.sent, r.received, r.lost, r.late, r.min_us, r.max_us, r.mean_us, r.p50_us,
                                r.p95_us, r.p99_us, r.jitter_us
                            ),
                        );
                    }
                    "linktest_responder" => {
                        LinkTestResponder::new(n);
                    }
                    "runner" => {
                        let a = kv(args);
                        let target = (get(&a, "target_sys", 0) as u8, get(&a, "target_comp", 0) as u8);
                        let c = Arc::clone(&clock);
                        let r = LinkTestRunner::new(n, move || c.load(Ordering::SeqCst), target);
                        let out = Arc::clone(&lines);
                        r.set_on_ack(move |status, max_tail| push(&out, format!("event linktest_ack {} {}", status, max_tail)));
                        let out = Arc::clone(&lines);
                        let handle = r.clone();
                        r.set_on_done(move |res| {
                            let state = handle.state();
                            push(&out, done_line(state, res));
                        });
                        runner = Some(r);
                    }
                    "linktest_start" => {
                        let a = kv(args);
                        let params = LinkTestParams {
                            mode: get(&a, "mode", 0) as u8,
                            test_id: get(&a, "test_id", 1) as u8,
                            seed: get(&a, "seed", 1) as u32,
                            payload_size: get(&a, "payload_size", 64) as u16,
                            frame_count: get(&a, "frame_count", 0) as u32,
                            duration_ms: get(&a, "duration_ms", 0) as u32,
                            rate_hz: get(&a, "rate_hz", 0) as u16,
                        };
                        runner.as_ref().expect("no runner").start(n, params);
                    }
                    "linktest_stop" => {
                        runner.as_ref().expect("no runner").stop(n);
                    }
                    "prbs" => {
                        let (seed, test_id, seq, len) = (num(args[0]), num(args[1]), num(args[2]), num(args[3]));
                        push(&lines, format!("prbs {}", hex(&prbs(seed as u32, test_id as u8, seq as u32, len as usize))));
                    }
                    _ => {
                        eprintln!("unknown command {:?}", cmd);
                        std::process::exit(1);
                    }
                }
            }
        }
    }
    let node = node.unwrap_or_else(|| build(&profile_name, &node_args, &hb_args, &lines));
    let d = node.diagnostics();
    let r = d.reader;
    let line = format!(
        "diag {} {} {} {} {} {} {} {} {} {}",
        r.cnt_crc_failures, r.cnt_len_errors, r.cnt_seq_gaps, r.cnt_system_frames, r.cnt_system_rejected,
        d.rx_frames, d.rx_bytes, d.tx_frames, d.tx_bytes, d.peers_dropped
    );
    node.io().push(line);
    let mut stdout = std::io::stdout().lock();
    for l in lines.lock().unwrap().iter() {
        stdout.write_all(l.as_bytes()).unwrap();
        stdout.write_all(b"\n").unwrap();
    }
}
