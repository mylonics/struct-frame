// Rust node harness: sf_node_harness <sys> <comp> <interval_ms> [k]
//
// Runs a SystemNode on the Network profile with heartbeats enabled over binary stdin/stdout,
// using the real monotonic clock, and prints its events on stderr (one line each, the node
// driver's `event ...` format, tests/node/README.md). Used by tests/harness/relay.py.

use std::io::{Read, Write};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::time::{Duration, Instant};

use struct_frame_sdk::frame_profiles::PROFILE_NETWORK_CONFIG;
use struct_frame_sdk::sf_system::NodeState;
use struct_frame_sdk::system_node::{HeartbeatConfig, NodeConfig, NodeIo, Peer, SystemNode};

/// Frames go to stdout raw; events go to stderr, one line each.
struct Harness {
    out: std::io::Stdout,
}

fn event(text: String) {
    let mut err = std::io::stderr().lock();
    let _ = err.write_all(text.as_bytes());
    let _ = err.write_all(b"\n");
    let _ = err.flush();
}

impl NodeIo for Harness {
    fn write(&mut self, frame: &[u8]) -> bool {
        let mut out = self.out.lock();
        out.write_all(frame).is_ok() && out.flush().is_ok()
    }
    fn on_peer_up(&mut self, p: &Peer) {
        event(format!("event peer_up {} {}", p.sys_id, p.comp_id));
    }
    fn on_peer_down(&mut self, p: &Peer) {
        event(format!("event peer_down {} {}", p.sys_id, p.comp_id));
    }
    fn on_restart(&mut self, p: &Peer) {
        event(format!("event restart {} {} {} {}", p.sys_id, p.comp_id, p.counter, p.uptime_ms));
    }
    fn on_state_change(&mut self, p: &Peer, old: u8) {
        event(format!("event state_change {} {} {} {}", p.sys_id, p.comp_id, old, p.state));
    }
    fn on_schema_mismatch(&mut self, p: &Peer, h: u32) {
        event(format!("event schema_mismatch {} {} 0x{:08x}", p.sys_id, p.comp_id, h));
    }
}

fn arg(args: &[String], i: usize, default: Option<u32>) -> u32 {
    match args.get(i) {
        Some(s) => s.parse().unwrap_or_else(|_| usage()),
        None => default.unwrap_or_else(|| usage()),
    }
}

fn usage() -> ! {
    eprintln!("usage: sf_node_harness <sys> <comp> <interval_ms> [k]");
    std::process::exit(64);
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let settings = NodeConfig {
        sys_id: arg(&args, 1, None) as u8,
        comp_id: arg(&args, 2, None) as u8,
        heartbeat: HeartbeatConfig {
            enabled: true,
            interval_ms: arg(&args, 3, None) as u16,
            timeout_factor: arg(&args, 4, Some(3)),
            ..Default::default()
        },
        ..Default::default()
    };
    let mut node = SystemNode::new(PROFILE_NETWORK_CONFIG, |_| None, Harness { out: std::io::stdout() }, settings);
    node.state = NodeState::ACTIVE as u8;

    let start = Instant::now();
    let now_ms = || start.elapsed().as_millis() as u32; // wraps like a u32 tick counter

    // stdin is read on its own thread; the node lives on this one, fed through a channel.
    let (tx, rx) = mpsc::channel::<Vec<u8>>();
    std::thread::spawn(move || {
        let mut stdin = std::io::stdin().lock();
        let mut buf = [0u8; 4096];
        loop {
            match stdin.read(&mut buf) {
                Ok(0) => return,
                Ok(n) => {
                    if tx.send(buf[..n].to_vec()).is_err() {
                        return;
                    }
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {}
                Err(_) => return,
            }
        }
    });

    event("ready".to_string());
    loop {
        match rx.recv_timeout(Duration::from_millis(2)) {
            Ok(data) => {
                node.feed(&data, now_ms());
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => break,
        }
        node.poll(now_ms());
    }
}
