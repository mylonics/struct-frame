// Rust node driver: replays a node script from stdin and prints the transcript.
//
// The script and transcript formats are specified in tests/node/README.md; every language's
// driver must print the same transcript for the same script (tests/test_node_cross_lang.py).

use std::io::{Read, Write};

use struct_frame_sdk as sf;
use struct_frame_sdk::frame_base::{FrameMsgInfo, MessageInfo, StructFrameMessage};
use struct_frame_sdk::frame_profiles::ProfileConfig;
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

/// The node's link: records writes and events as transcript lines.
struct Transcript {
    out: Vec<String>,
    fail: u64,
}

impl NodeIo for Transcript {
    fn write(&mut self, frame: &[u8]) -> bool {
        if self.fail > 0 {
            self.fail -= 1;
            self.out.push(format!("blocked {}", hex(frame)));
            return false;
        }
        self.out.push(format!("tx {}", hex(frame)));
        true
    }
    fn on_peer_up(&mut self, p: &Peer) {
        self.out.push(format!("event peer_up {} {}", p.sys_id, p.comp_id));
    }
    fn on_peer_down(&mut self, p: &Peer) {
        self.out.push(format!("event peer_down {} {}", p.sys_id, p.comp_id));
    }
    fn on_restart(&mut self, p: &Peer) {
        self.out.push(format!("event restart {} {} {} {}", p.sys_id, p.comp_id, p.counter, p.uptime_ms));
    }
    fn on_state_change(&mut self, p: &Peer, old: u8) {
        self.out.push(format!("event state_change {} {} {} {}", p.sys_id, p.comp_id, old, p.state));
    }
    fn on_schema_mismatch(&mut self, p: &Peer, h: u32) {
        self.out.push(format!("event schema_mismatch {} {} 0x{:08x}", p.sys_id, p.comp_id, h));
    }
    fn on_link_stats(&mut self, p: &Peer, s: &LinkStats) {
        self.out.push(format!(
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

fn build(profile_name: &str, node_args: &[(String, u64)], hb_args: &[(String, u64)]) -> SystemNode<Transcript> {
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
    SystemNode::new(profile(profile_name), get_info, Transcript { out: Vec::new(), fail: 0 }, settings)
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
        node.io_mut().out.push(line);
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

    for line in text.lines() {
        let words: Vec<&str> = line.split('#').next().unwrap_or("").split_whitespace().collect();
        let Some((&cmd, args)) = words.split_first() else { continue };
        match cmd {
            "profile" => profile_name = args[0].to_string(),
            "node" => node_args = kv(args),
            "heartbeat" => hb_args = kv(args),
            _ => {
                let n = node.get_or_insert_with(|| build(&profile_name, &node_args, &hb_args));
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
                        let lines: Vec<String> = n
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
                        n.io_mut().out.extend(lines);
                    }
                    _ => {
                        eprintln!("unknown command {:?}", cmd);
                        std::process::exit(1);
                    }
                }
            }
        }
    }
    let mut node = node.unwrap_or_else(|| build(&profile_name, &node_args, &hb_args));
    let d = node.diagnostics();
    let r = d.reader;
    let line = format!(
        "diag {} {} {} {} {} {} {} {} {} {}",
        r.cnt_crc_failures, r.cnt_len_errors, r.cnt_seq_gaps, r.cnt_system_frames, r.cnt_system_rejected,
        d.rx_frames, d.rx_bytes, d.tx_frames, d.tx_bytes, d.peers_dropped
    );
    node.io_mut().out.push(line);
    let mut stdout = std::io::stdout().lock();
    for l in &node.io().out {
        stdout.write_all(l.as_bytes()).unwrap();
        stdout.write_all(b"\n").unwrap();
    }
}
