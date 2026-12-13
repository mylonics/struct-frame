// Rust node harness: sf_node_harness <sys> <comp> <interval_ms> [k] [mode ...]
//
// Runs a SystemNode on the Network profile with heartbeats enabled over binary stdin/stdout,
// using the real monotonic clock, and prints its events on stderr (one line each, the node
// driver's `event ...` format, tests/node/README.md). Used by tests/harness/relay.py.
//
// Modes (after k), as in the Python harness:
//
// * none: answer Pings (always on) and serve link tests (`LinkTestResponder`).
// * `latency <count> <target_sys> <target_comp> [padding]`: once the target is up, send
//   `count` Pings 10 ms apart, wait 500 ms, expire, print the `latency ...` line and exit.
// * `linktest <mode> <frames> <payload> <target_sys> <target_comp>`: once the target is up, run
//   one link-test session (UPLINK 0, DOWNLINK 1, ECHO 2; rate unlimited), stop 300 ms after the
//   sending side is done, print the `event linktest_done ...` line and exit.

use std::io::{Read, Write};
use std::sync::mpsc::{self, Receiver, RecvTimeoutError, TryRecvError};
use std::time::{Duration, Instant};

use struct_frame_sdk::frame_profiles::PROFILE_NETWORK_CONFIG;
use struct_frame_sdk::latency::{LatencyProbe, LatencyProbeConfig};
use struct_frame_sdk::link_test::{LinkTestParams, LinkTestResponder, LinkTestRunner, RunnerState};
use struct_frame_sdk::sf_system::{LinkTestMode, NodeState};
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
    eprintln!("usage: sf_node_harness <sys> <comp> <interval_ms> [k] [latency|linktest ...]");
    std::process::exit(64);
}

/// The node and its input: one thread, stdin bytes arrive through a channel.
struct Session {
    node: SystemNode<Harness>,
    rx: Receiver<Vec<u8>>,
    start: Instant,
    done: bool,
}

impl Session {
    fn now_ms(&self) -> u32 {
        self.start.elapsed().as_millis() as u32 // wraps like a u32 tick counter
    }

    fn feed(&mut self, data: &[u8]) {
        let now = self.now_ms();
        self.node.feed(data, now);
    }

    /// Feed what arrives within ~2 ms, then poll.
    fn step(&mut self) {
        match self.rx.recv_timeout(Duration::from_millis(2)) {
            Ok(data) => {
                self.feed(&data);
                loop {
                    match self.rx.try_recv() {
                        Ok(data) => self.feed(&data),
                        Err(TryRecvError::Empty) => break,
                        Err(TryRecvError::Disconnected) => {
                            self.done = true;
                            break;
                        }
                    }
                }
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => self.done = true,
        }
        let now = self.now_ms();
        self.node.poll(now);
    }

    /// Step until `cond` holds (true) or `timeout_ms` passes or stdin closes (false).
    fn wait(&mut self, mut cond: impl FnMut(&SystemNode<Harness>) -> bool, timeout_ms: u64) -> bool {
        let end = Instant::now() + Duration::from_millis(timeout_ms);
        while !self.done && Instant::now() < end {
            if cond(&self.node) {
                return true;
            }
            self.step();
        }
        false
    }

    fn target_up(node: &SystemNode<Harness>, target: (u8, u8)) -> bool {
        node.peers().iter().any(|p| (p.sys_id, p.comp_id) == target && p.up)
    }
}

fn latency_mode(h: &mut Session, mode: &[String]) -> i32 {
    let num = |i: usize| -> u64 { mode.get(i).map_or_else(|| usage(), |s| s.parse().unwrap_or_else(|_| usage())) };
    let (count, target) = (num(1), (num(2) as u8, num(3) as u8));
    let padding = if mode.len() > 4 { num(4) as usize } else { 0 };
    let start = h.start;
    let config = LatencyProbeConfig { target, padding, timeout_us: 400_000 };
    let probe = match LatencyProbe::new(&mut h.node, move || start.elapsed().as_micros() as u64, config) {
        Ok(p) => p,
        Err(e) => {
            event(format!("error {}", e));
            return 2;
        }
    };
    if !h.wait(|n| Session::target_up(n, target), 10_000) {
        event("error target not up".to_string());
        return 2;
    }
    for _ in 0..count {
        probe.send(&mut h.node);
        h.wait(|_| false, 10);
    }
    let p = probe.clone();
    h.wait(move |_| p.outstanding() == 0, 500);
    probe.expire();
    let r = probe.report();
    event(format!(
        "latency {} {} {} {} {} {} {:.3} {} {} {} {:.3}",
        r.sent, r.received, r.lost, r.late, r.min_us, r.max_us, r.mean_us, r.p50_us, r.p95_us, r.p99_us, r.jitter_us
    ));
    0
}

fn linktest_mode(h: &mut Session, mode: &[String]) -> i32 {
    let num = |i: usize| -> u64 { mode.get(i).map_or_else(|| usage(), |s| s.parse().unwrap_or_else(|_| usage())) };
    let (lmode, frames, payload, target) = (num(1) as u8, num(2) as u32, num(3) as u16, (num(4) as u8, num(5) as u8));
    let start = h.start;
    let runner = LinkTestRunner::new(&mut h.node, move || start.elapsed().as_micros() as u64, target);
    if !h.wait(|n| Session::target_up(n, target), 10_000) {
        event("error target not up".to_string());
        return 2;
    }
    let params = LinkTestParams { mode: lmode, test_id: 1, seed: 0xC0FFEE, payload_size: payload, frame_count: frames, ..Default::default() };
    runner.start(&mut h.node, params);
    let r = runner.clone();
    if !h.wait(move |_| r.state() != RunnerState::Starting, 2000) {
        event("error no ack".to_string());
        return 2;
    }
    let r = runner.clone();
    h.wait(move |_| r.state() != RunnerState::Running || r.sending_done(), 30_000);
    if lmode != LinkTestMode::UPLINK as u8 {
        // DOWNLINK/ECHO: give the last frames time to arrive.
        let r = runner.clone();
        h.wait(move |_| r.received().is_some_and(|n| n >= frames), 5000);
    }
    h.wait(|_| false, 300);
    runner.stop(&mut h.node);
    let r = runner.clone();
    h.wait(move |_| matches!(r.state(), RunnerState::Done | RunnerState::Failed), 2000);
    match runner.result().and_then(|res| res.report.map(|r| (res.status, r))) {
        None => event(format!("event linktest_done {} {}", runner.state(), runner.status())),
        Some((status, r)) => event(format!(
            "event linktest_done {} {} {} {} {} {} {} {} {} {} {}",
            runner.state(), status, r.frames_received, r.frames_corrupted, r.frames_lost, r.frames_duplicate,
            r.frames_reordered, r.bytes_received, r.first_to_last_us, r.crc_failures, r.sync_recoveries
        )),
    }
    0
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

    let mode: Vec<String> = args.iter().skip(5).cloned().collect();
    if mode.is_empty() {
        LinkTestResponder::new(&mut node);
    }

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

    let mut h = Session { node, rx, start: Instant::now(), done: false };
    event("ready".to_string());
    let code = match mode.first().map(String::as_str) {
        Some("latency") => latency_mode(&mut h, &mode),
        Some("linktest") => linktest_mode(&mut h, &mode),
        Some(_) => usage(),
        None => {
            while !h.done {
                h.step();
            }
            0
        }
    };
    std::process::exit(code);
}
