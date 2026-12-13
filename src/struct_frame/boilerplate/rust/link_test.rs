// Link tests: throughput and integrity sessions between two nodes (conformance section 9.7).
//
// A session is started by an initiator (`LinkTestRunner`) and served by a responder
// (`LinkTestResponder`). Data frames are `LinkTestData` messages whose tail is a pseudo-random
// pattern (`prbs`) both sides can compute, so the receiving side can tell received, lost,
// duplicate, reordered and corrupted frames apart exactly (`LinkTestCounter`).
//
// Modes: UPLINK (the initiator sends, the responder counts and reports), DOWNLINK (the
// responder sends, the initiator counts) and ECHO (the initiator sends, the responder sends
// each frame back, the initiator counts). Everything is sans-IO: the types run inside a
// `SystemNode` (its `poll` drives the senders) and read time only from the node's milliseconds
// and, on the initiator, a microsecond clock callback.
//
// The responder and the runner register handlers and a poller on the node and share their
// state with them, so the value you keep (cloneable) reads and drives the same session. The
// runner's methods that send take the node: `runner.start(&mut node, ...)`.

use std::sync::{Arc, Mutex, MutexGuard};

use crate::frame_base::FrameMsgInfo;
use crate::latency::ClockUs;
use crate::sf_system::{
    Capability, LinkTestAck, LinkTestData, LinkTestMode, LinkTestReport, LinkTestStart, LinkTestStatus,
    LinkTestStop,
};
use crate::system_frames;
use crate::system_node::{u32_diff, NodeIo, SystemNode};

/// Sequence numbers remembered below the highest one.
pub const WINDOW: u32 = 256;
/// Data frames a sender writes per poll at most.
pub const MAX_BURST: u32 = 32;
/// A responder ends a session after `duration_ms` + this without data.
pub const IDLE_GRACE_MS: u32 = 2000;

const UPLINK: u8 = LinkTestMode::UPLINK as u8;
const DOWNLINK: u8 = LinkTestMode::DOWNLINK as u8;
const ECHO: u8 = LinkTestMode::ECHO as u8;
const OK: u8 = LinkTestStatus::OK as u8;

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

// --------------------------------------------------------------------------- PRBS

/// The splitmix32 finalizer that seeds `prbs`.
pub fn splitmix32(x: u32) -> u32 {
    let mut x = x.wrapping_add(0x9E37_79B9);
    x ^= x >> 16;
    x = x.wrapping_mul(0x85EB_CA6B);
    x ^= x >> 13;
    x = x.wrapping_mul(0xC2B2_AE35);
    x ^= x >> 16;
    x
}

/// Fill `out` with the pattern of data frame `seq`: xorshift32 seeded from (seed, test_id, seq).
pub fn prbs_fill(seed: u32, test_id: u8, seq: u32, out: &mut [u8]) {
    let mut x = splitmix32(splitmix32(seed ^ test_id as u32) ^ seq);
    if x == 0 {
        x = 0x9E37_79B9;
    }
    for b in out.iter_mut() {
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
        *b = x as u8;
    }
}

/// The `n`-byte pattern of data frame `seq`.
pub fn prbs(seed: u32, test_id: u8, seq: u32, n: usize) -> Vec<u8> {
    let mut out = vec![0u8; n];
    prbs_fill(seed, test_id, seq, &mut out);
    out
}

// --------------------------------------------------------------------------- counting

/// The receiving side's counters (section 9.7). Feed every data frame of the session to `add`.
#[derive(Debug, Clone)]
pub struct LinkTestCounter {
    pub seed: u32,
    pub test_id: u8,
    pub payload_size: u16,
    pub frame_count: u32,
    pub crc_start: u32,
    pub sync_start: u32,
    /// Highest sequence number received (-1: none yet).
    pub highest: i64,
    /// Sequence numbers in (highest - WINDOW, highest], by `seq % WINDOW`.
    seen: [u64; 4],
    missing: i64,
    pub received: u32,
    pub corrupted: u32,
    pub duplicate: u32,
    pub reordered: u32,
    pub bytes_received: u64,
    pub first_us: Option<u64>,
    pub last_us: u64,
    pattern: Vec<u8>,
}

impl LinkTestCounter {
    pub fn new(seed: u32, test_id: u8, payload_size: u16, frame_count: u32, crc_start: u32, sync_start: u32) -> Self {
        LinkTestCounter {
            seed,
            test_id,
            payload_size,
            frame_count,
            crc_start,
            sync_start,
            highest: -1,
            seen: [0; 4],
            missing: 0,
            received: 0,
            corrupted: 0,
            duplicate: 0,
            reordered: 0,
            bytes_received: 0,
            first_us: None,
            last_us: 0,
            pattern: vec![0; payload_size as usize],
        }
    }

    fn bit(seq: i64) -> (usize, u64) {
        let i = (seq as u64 % WINDOW as u64) as usize;
        (i / 64, 1u64 << (i % 64))
    }

    fn is_seen(&self, seq: i64) -> bool {
        let (w, m) = Self::bit(seq);
        self.seen[w] & m != 0
    }

    fn set_seen(&mut self, seq: i64) {
        let (w, m) = Self::bit(seq);
        self.seen[w] |= m;
    }

    /// Count data frame `seq` with payload `tail`, `wire_len` bytes on the wire, received at
    /// `now_us`.
    pub fn add(&mut self, seq: u32, tail: &[u8], wire_len: usize, now_us: u64) {
        prbs_fill(self.seed, self.test_id, seq, &mut self.pattern);
        if tail != self.pattern.as_slice() {
            self.corrupted = self.corrupted.wrapping_add(1);
            return;
        }
        let seq = seq as i64;
        let window = WINDOW as i64;
        if seq > self.highest {
            self.missing += seq - self.highest - 1;
            if seq - self.highest >= window {
                self.seen = [0; 4];
            } else {
                for s in self.highest + 1..seq {
                    let (w, m) = Self::bit(s);
                    self.seen[w] &= !m;
                }
            }
            self.highest = seq;
            self.set_seen(seq);
        } else if seq > self.highest - window {
            if self.is_seen(seq) {
                self.duplicate = self.duplicate.wrapping_add(1);
                return;
            }
            self.reordered = self.reordered.wrapping_add(1);
            self.missing -= 1;
            self.set_seen(seq);
        } else {
            self.duplicate = self.duplicate.wrapping_add(1); // older than the window
            return;
        }
        self.received = self.received.wrapping_add(1);
        self.bytes_received = self.bytes_received.wrapping_add(wire_len as u64);
        if self.first_us.is_none() {
            self.first_us = Some(now_us);
        }
        self.last_us = now_us;
    }

    /// Frames lost so far (gaps, plus the frames after the highest when `frame_count` is set).
    pub fn lost(&self) -> i64 {
        let mut lost = self.missing;
        if self.frame_count != 0 && self.highest + 1 < self.frame_count as i64 {
            lost += self.frame_count as i64 - (self.highest + 1);
        }
        lost
    }

    /// The session's report; `crc_now` and `sync_now` are the receiving reader's counters now.
    pub fn report(&self, crc_now: u32, sync_now: u32) -> LinkTestReport {
        let span = self.first_us.map_or(0, |first| self.last_us.wrapping_sub(first));
        LinkTestReport {
            bytes_received: self.bytes_received,
            frames_received: self.received,
            frames_corrupted: self.corrupted,
            frames_lost: self.lost() as u32,
            frames_duplicate: self.duplicate,
            frames_reordered: self.reordered,
            first_to_last_us: span as u32,
            crc_failures: crc_now.wrapping_sub(self.crc_start),
            sync_recoveries: sync_now.wrapping_sub(self.sync_start),
            test_id: self.test_id,
        }
    }
}

// --------------------------------------------------------------------------- sending

/// Sends a session's data frames from `poll`: paced at `rate_hz` (0 = as fast as the link
/// accepts, at most MAX_BURST per poll), until `frame_count` frames or `duration_ms`
/// (0 = unlimited). A refused frame is retried on the next poll, never skipped.
struct DataSender {
    start: LinkTestStart,
    start_ms: u32,
    next_seq: u32,
    done: bool,
    pattern: Vec<u8>,
}

impl DataSender {
    fn new(start: &LinkTestStart, start_ms: u32) -> Self {
        DataSender {
            start: start.clone(),
            start_ms,
            next_seq: 0,
            done: false,
            pattern: vec![0; start.payload_size as usize],
        }
    }

    fn poll<I: NodeIo>(&mut self, node: &mut SystemNode<I>, now_ms: u32) -> u32 {
        let s = &self.start;
        let mut sent = 0;
        while !self.done && sent < MAX_BURST {
            if s.frame_count != 0 && self.next_seq >= s.frame_count {
                self.done = true;
                break;
            }
            if s.duration_ms != 0 && u32_diff(now_ms, self.start_ms) as i64 >= s.duration_ms as i64 {
                self.done = true;
                break;
            }
            if s.rate_hz != 0 {
                let due = self.start_ms.wrapping_add((self.next_seq as u64 * 1000 / s.rate_hz as u64) as u32);
                if u32_diff(now_ms, due) < 0 {
                    break;
                }
            }
            let data = LinkTestData { seq: self.next_seq, test_id: s.test_id };
            prbs_fill(s.seed, s.test_id, self.next_seq, &mut self.pattern);
            if !node.send_system(&data, &self.pattern) {
                break;
            }
            self.next_seq = self.next_seq.wrapping_add(1);
            sent += 1;
        }
        sent
    }
}

fn snapshot<I: NodeIo>(node: &SystemNode<I>) -> (u32, u32) {
    let d = node.diagnostics().reader;
    (d.cnt_crc_failures, d.cnt_sync_recoveries)
}

fn start_bytes(start: &LinkTestStart) -> [u8; LinkTestStart::MAX_SIZE] {
    let mut buf = [0u8; LinkTestStart::MAX_SIZE];
    start.pack_max_size(&mut buf);
    buf
}

// --------------------------------------------------------------------------- responder

struct Session {
    peer: (u8, u8),
    start: LinkTestStart,
    last_ms: u32,
    counter: Option<LinkTestCounter>,
    sender: Option<DataSender>,
}

#[derive(Default)]
struct ResponderState {
    session: Option<Session>,
    last_report: Option<LinkTestReport>,
}

/// Serves link-test sessions on a node (one at a time). Enable it with
/// `LinkTestResponder::new(&mut node)`; it sets `Capability::LINK_TEST` in the node's heartbeats.
#[derive(Clone)]
pub struct LinkTestResponder {
    state: Arc<Mutex<ResponderState>>,
}

impl LinkTestResponder {
    /// Register the responder's handlers and poller on `node`.
    pub fn new<I: NodeIo>(node: &mut SystemNode<I>) -> Self {
        let state = Arc::new(Mutex::new(ResponderState::default()));
        let cap = Capability::LINK_TEST as u8;
        let st = Arc::clone(&state);
        node.register(
            LinkTestStart::MSG_ID,
            cap,
            Box::new(move |node: &mut SystemNode<I>, frame: &FrameMsgInfo, now_ms: u32| {
                if let Some((start, _)) = system_frames::decode::<LinkTestStart>(frame) {
                    Self::on_start(&mut lock(&st), node, frame, &start, now_ms);
                }
            }),
        );
        let st = Arc::clone(&state);
        node.register(
            LinkTestData::MSG_ID,
            cap,
            Box::new(move |node: &mut SystemNode<I>, frame: &FrameMsgInfo, now_ms: u32| {
                if let Some((data, tail)) = system_frames::decode::<LinkTestData>(frame) {
                    Self::on_data(&mut lock(&st), node, frame, &data, &tail, now_ms);
                }
            }),
        );
        let st = Arc::clone(&state);
        node.register(
            LinkTestStop::MSG_ID,
            cap,
            Box::new(move |node: &mut SystemNode<I>, frame: &FrameMsgInfo, _now_ms: u32| {
                if let Some((stop, _)) = system_frames::decode::<LinkTestStop>(frame) {
                    Self::on_stop(&mut lock(&st), node, frame, &stop);
                }
            }),
        );
        let st = Arc::clone(&state);
        node.add_poller(Box::new(move |node: &mut SystemNode<I>, now_ms: u32| {
            Self::poll(&mut lock(&st), node, now_ms);
        }));
        LinkTestResponder { state }
    }

    /// True while a session runs.
    pub fn active(&self) -> bool {
        lock(&self.state).session.is_some()
    }

    /// The report of the last UPLINK session (resent when its Stop is repeated).
    pub fn last_report(&self) -> Option<LinkTestReport> {
        lock(&self.state).last_report.clone()
    }

    fn ack<I: NodeIo>(node: &mut SystemNode<I>, test_id: u8, status: u8) {
        let limit = system_frames::tail_limit(node.config(), LinkTestData::MSG_ID);
        node.send_system(&LinkTestAck { max_tail: limit as u16, test_id, status }, &[]);
    }

    fn on_start<I: NodeIo>(
        st: &mut ResponderState,
        node: &mut SystemNode<I>,
        frame: &FrameMsgInfo,
        start: &LinkTestStart,
        now_ms: u32,
    ) {
        if !node.addressed_to_me(start.target_sys, start.target_comp) {
            return;
        }
        let peer = (frame.system_id, frame.component_id);
        if let Some(s) = &st.session {
            let same = s.peer == peer && start_bytes(&s.start) == start_bytes(start);
            Self::ack(node, start.test_id, if same { OK } else { LinkTestStatus::BUSY as u8 });
            return;
        }
        let limit = system_frames::tail_limit(node.config(), LinkTestData::MSG_ID);
        let status = if !matches!(start.mode, UPLINK | DOWNLINK | ECHO) {
            LinkTestStatus::UNSUPPORTED as u8
        } else if start.payload_size as usize > limit {
            LinkTestStatus::TOO_LARGE as u8
        } else {
            let (crc, sync) = snapshot(node);
            st.session = Some(Session {
                peer,
                start: start.clone(),
                last_ms: now_ms,
                counter: (start.mode == UPLINK).then(|| {
                    LinkTestCounter::new(start.seed, start.test_id, start.payload_size, start.frame_count, crc, sync)
                }),
                sender: (start.mode == DOWNLINK).then(|| DataSender::new(start, now_ms)),
            });
            st.last_report = None;
            OK
        };
        Self::ack(node, start.test_id, status);
    }

    fn on_data<I: NodeIo>(
        st: &mut ResponderState,
        node: &mut SystemNode<I>,
        frame: &FrameMsgInfo,
        data: &LinkTestData,
        tail: &[u8],
        now_ms: u32,
    ) {
        let Some(s) = st.session.as_mut() else { return };
        if data.test_id != s.start.test_id || (frame.system_id, frame.component_id) != s.peer {
            return;
        }
        s.last_ms = now_ms;
        match s.start.mode {
            UPLINK => {
                if let Some(c) = s.counter.as_mut() {
                    c.add(data.seq, tail, frame.frame_size, now_ms as u64 * 1000);
                }
            }
            ECHO => {
                node.send_system(data, tail); // sent back unchanged; refused echoes are dropped
            }
            _ => {}
        }
    }

    fn on_stop<I: NodeIo>(st: &mut ResponderState, node: &mut SystemNode<I>, frame: &FrameMsgInfo, stop: &LinkTestStop) {
        let Some(s) = &st.session else {
            if let Some(r) = &st.last_report {
                if r.test_id == stop.test_id {
                    node.send_system(r, &[]);
                }
            }
            return;
        };
        if stop.test_id != s.start.test_id || (frame.system_id, frame.component_id) != s.peer {
            return;
        }
        if let Some(c) = &s.counter {
            let (crc, sync) = snapshot(node);
            let report = c.report(crc, sync);
            node.send_system(&report, &[]);
            st.last_report = Some(report);
        }
        st.session = None;
    }

    fn poll<I: NodeIo>(st: &mut ResponderState, node: &mut SystemNode<I>, now_ms: u32) {
        let Some(s) = st.session.as_mut() else { return };
        match s.sender.as_mut() {
            Some(sender) if !sender.done => {
                if sender.poll(node, now_ms) > 0 {
                    s.last_ms = now_ms;
                }
            }
            _ => {
                if u32_diff(now_ms, s.last_ms) as i64 > s.start.duration_ms as i64 + IDLE_GRACE_MS as i64 {
                    st.session = None; // the initiator went away
                }
            }
        }
    }
}

// --------------------------------------------------------------------------- initiator

/// A finished session: the receiving side's report plus derived rates.
#[derive(Debug, Clone)]
pub struct LinkTestResult {
    /// The responder's LinkTestStatus.
    pub status: u8,
    /// The receiving side's report (None when the session failed).
    pub report: Option<LinkTestReport>,
    pub payload_size: u16,
}

impl LinkTestResult {
    fn per_s(&self, amount: impl Fn(&LinkTestReport) -> f64) -> f64 {
        match &self.report {
            Some(r) if r.first_to_last_us != 0 => amount(r) * 1e6 / r.first_to_last_us as f64,
            _ => 0.0,
        }
    }

    /// Wire bytes per second.
    pub fn bytes_per_s(&self) -> f64 {
        self.per_s(|r| r.bytes_received as f64)
    }

    /// Frames per second.
    pub fn frames_per_s(&self) -> f64 {
        self.per_s(|r| r.frames_received as f64)
    }

    /// Payload bytes per second.
    pub fn goodput_bytes_per_s(&self) -> f64 {
        let payload = self.payload_size as f64;
        self.per_s(|r| r.frames_received as f64 * payload)
    }

    /// Integrity: no corrupted, lost or duplicate frames.
    pub fn passed(&self) -> bool {
        matches!(&self.report, Some(r) if self.status == OK && r.frames_corrupted == 0
            && r.frames_lost == 0 && r.frames_duplicate == 0)
    }
}

/// The state of a `LinkTestRunner`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RunnerState {
    Idle,
    Starting,
    Running,
    Stopping,
    Done,
    Failed,
}

impl RunnerState {
    /// The state's name as the other runtimes spell it (`idle`, `starting`, ...).
    pub fn as_str(self) -> &'static str {
        match self {
            RunnerState::Idle => "idle",
            RunnerState::Starting => "starting",
            RunnerState::Running => "running",
            RunnerState::Stopping => "stopping",
            RunnerState::Done => "done",
            RunnerState::Failed => "failed",
        }
    }
}

impl std::fmt::Display for RunnerState {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Parameters of a session started by `LinkTestRunner::start`.
#[derive(Debug, Clone, Copy)]
pub struct LinkTestParams {
    /// A LinkTestMode value.
    pub mode: u8,
    pub test_id: u8,
    pub seed: u32,
    pub payload_size: u16,
    /// Data frames to send (0 = until stopped or `duration_ms`).
    pub frame_count: u32,
    /// Test length in ms (0 = until stopped or `frame_count`).
    pub duration_ms: u32,
    /// Frames per second (0 = as fast as the link accepts).
    pub rate_hz: u16,
}

impl Default for LinkTestParams {
    fn default() -> Self {
        LinkTestParams { mode: UPLINK, test_id: 1, seed: 1, payload_size: 64, frame_count: 0, duration_ms: 0, rate_hz: 0 }
    }
}

/// Called when the runner gets its Ack: `(status, max_tail)`.
pub type AckCallback = Box<dyn FnMut(u8, u16) + Send>;
/// Called when a session finishes (done or failed).
pub type DoneCallback = Box<dyn FnMut(&LinkTestResult) + Send>;

struct RunnerInner {
    clock_us: ClockUs,
    target: (u8, u8),
    state: RunnerState,
    status: u8,
    max_tail: u16,
    result: Option<LinkTestResult>,
    on_ack: Option<AckCallback>,
    on_done: Option<DoneCallback>,
    start: Option<LinkTestStart>,
    sender: Option<DataSender>,
    counter: Option<LinkTestCounter>,
}

/// Callbacks to run once the runner's lock is released.
#[derive(Default)]
struct Pending {
    ack: Option<(u8, u16)>,
    done: Option<LinkTestResult>,
}

impl RunnerInner {
    fn is_from_target(&self, frame: &FrameMsgInfo) -> bool {
        self.target == (0, 0) || (frame.system_id, frame.component_id) == self.target
    }

    fn finish(&mut self, report: Option<LinkTestReport>, pending: &mut Pending) {
        if report.is_some() {
            self.state = RunnerState::Done;
        }
        let payload_size = self.start.as_ref().map_or(0, |s| s.payload_size);
        let result = LinkTestResult { status: self.status, report, payload_size };
        self.result = Some(result.clone());
        pending.done = Some(result);
    }
}

/// Runs one link-test session at a time against `target` (`(sys, comp)`; `(0, 0)` = any node).
///
/// `start` sends LinkTestStart; once the responder acks OK the session runs (the node's `poll`
/// sends the data in UPLINK and ECHO). `stop` ends it: in UPLINK the result comes with the
/// responder's LinkTestReport, in DOWNLINK and ECHO it is counted here.
#[derive(Clone)]
pub struct LinkTestRunner {
    inner: Arc<Mutex<RunnerInner>>,
}

impl LinkTestRunner {
    /// A runner on `node` (it registers the node's LinkTestAck, LinkTestData and LinkTestReport
    /// handlers and a poller). `clock_us` timestamps the data frames this side counts.
    pub fn new<I: NodeIo>(node: &mut SystemNode<I>, clock_us: impl FnMut() -> u64 + Send + 'static, target: (u8, u8)) -> Self {
        let inner = Arc::new(Mutex::new(RunnerInner {
            clock_us: Box::new(clock_us),
            target,
            state: RunnerState::Idle,
            status: OK,
            max_tail: 0,
            result: None,
            on_ack: None,
            on_done: None,
            start: None,
            sender: None,
            counter: None,
        }));
        let runner = LinkTestRunner { inner };
        let r = runner.clone();
        node.register(
            LinkTestAck::MSG_ID,
            0,
            Box::new(move |node: &mut SystemNode<I>, frame: &FrameMsgInfo, now_ms: u32| {
                if let Some((ack, _)) = system_frames::decode::<LinkTestAck>(frame) {
                    r.on_ack_frame(node, frame, &ack, now_ms);
                }
            }),
        );
        let r = runner.clone();
        node.register(
            LinkTestData::MSG_ID,
            0,
            Box::new(move |_node: &mut SystemNode<I>, frame: &FrameMsgInfo, _now_ms: u32| {
                if let Some((data, tail)) = system_frames::decode::<LinkTestData>(frame) {
                    let mut g = lock(&r.inner);
                    let inner = &mut *g;
                    let matches = matches!(inner.state, RunnerState::Running | RunnerState::Stopping)
                        && inner.start.as_ref().is_some_and(|s| s.test_id == data.test_id)
                        && inner.is_from_target(frame);
                    if matches && inner.counter.is_some() {
                        let now = (inner.clock_us)();
                        if let Some(c) = inner.counter.as_mut() {
                            c.add(data.seq, &tail, frame.frame_size, now);
                        }
                    }
                }
            }),
        );
        let r = runner.clone();
        node.register(
            LinkTestReport::MSG_ID,
            0,
            Box::new(move |_node: &mut SystemNode<I>, frame: &FrameMsgInfo, _now_ms: u32| {
                if let Some((report, _)) = system_frames::decode::<LinkTestReport>(frame) {
                    let mut pending = Pending::default();
                    {
                        let mut g = lock(&r.inner);
                        let ok = g.state == RunnerState::Stopping
                            && g.start.as_ref().is_some_and(|s| s.mode == UPLINK && s.test_id == report.test_id)
                            && g.is_from_target(frame);
                        if ok {
                            g.finish(Some(report), &mut pending);
                        }
                    }
                    r.run_pending(pending);
                }
            }),
        );
        let r = runner.clone();
        node.add_poller(Box::new(move |node: &mut SystemNode<I>, now_ms: u32| {
            let mut g = lock(&r.inner);
            if g.state == RunnerState::Running {
                if let Some(sender) = g.sender.as_mut() {
                    sender.poll(node, now_ms);
                }
            }
        }));
        runner
    }

    /// Call `f(status, max_tail)` when the Ack arrives (outside the runner's lock).
    pub fn set_on_ack(&self, f: impl FnMut(u8, u16) + Send + 'static) {
        lock(&self.inner).on_ack = Some(Box::new(f));
    }

    /// Call `f(result)` when the session finishes (outside the runner's lock).
    pub fn set_on_done(&self, f: impl FnMut(&LinkTestResult) + Send + 'static) {
        lock(&self.inner).on_done = Some(Box::new(f));
    }

    fn run_pending(&self, pending: Pending) {
        if let Some((status, max_tail)) = pending.ack {
            let cb = lock(&self.inner).on_ack.take();
            if let Some(mut cb) = cb {
                cb(status, max_tail);
                let mut g = lock(&self.inner);
                if g.on_ack.is_none() {
                    g.on_ack = Some(cb);
                }
            }
        }
        if let Some(result) = pending.done {
            let cb = lock(&self.inner).on_done.take();
            if let Some(mut cb) = cb {
                cb(&result);
                let mut g = lock(&self.inner);
                if g.on_done.is_none() {
                    g.on_done = Some(cb);
                }
            }
        }
    }

    fn on_ack_frame<I: NodeIo>(&self, node: &mut SystemNode<I>, frame: &FrameMsgInfo, ack: &LinkTestAck, now_ms: u32) {
        let mut pending = Pending::default();
        {
            let mut g = lock(&self.inner);
            let inner = &mut *g;
            let Some(start) = inner.start.clone() else { return };
            if inner.state != RunnerState::Starting || ack.test_id != start.test_id || !inner.is_from_target(frame) {
                return;
            }
            inner.status = ack.status;
            inner.max_tail = ack.max_tail;
            pending.ack = Some((ack.status, ack.max_tail));
            if ack.status != OK {
                inner.state = RunnerState::Failed;
                inner.finish(None, &mut pending);
            } else {
                inner.state = RunnerState::Running;
                if start.mode == UPLINK || start.mode == ECHO {
                    inner.sender = Some(DataSender::new(&start, now_ms));
                }
                if start.mode == DOWNLINK || start.mode == ECHO {
                    let (crc, sync) = snapshot(node);
                    inner.counter = Some(LinkTestCounter::new(
                        start.seed, start.test_id, start.payload_size, start.frame_count, crc, sync,
                    ));
                }
            }
        }
        // The Ack event comes before a failed session's done event, as in the other runtimes.
        self.run_pending(pending);
    }

    /// Send LinkTestStart (again, to retry a Start whose Ack was lost).
    pub fn start<I: NodeIo>(&self, node: &mut SystemNode<I>, params: LinkTestParams) -> bool {
        let mut g = lock(&self.inner);
        let start = LinkTestStart {
            frame_count: params.frame_count,
            duration_ms: params.duration_ms,
            seed: params.seed,
            payload_size: params.payload_size,
            rate_hz: params.rate_hz,
            test_id: params.test_id,
            mode: params.mode,
            target_sys: g.target.0,
            target_comp: g.target.1,
        };
        g.state = RunnerState::Starting;
        g.result = None;
        g.start = Some(start.clone());
        node.send_system(&start, &[])
    }

    /// Send LinkTestStop (again, to retry). DOWNLINK and ECHO finish at once. False when no
    /// session runs or the link would block.
    pub fn stop<I: NodeIo>(&self, node: &mut SystemNode<I>) -> bool {
        let mut pending = Pending::default();
        let ok;
        {
            let mut g = lock(&self.inner);
            let Some(start) = g.start.clone() else { return false };
            if !matches!(g.state, RunnerState::Running | RunnerState::Stopping) {
                return false;
            }
            ok = node.send_system(&LinkTestStop { test_id: start.test_id }, &[]);
            if start.mode == UPLINK {
                g.state = RunnerState::Stopping;
            } else if g.state == RunnerState::Running {
                let (crc, sync) = snapshot(node);
                let report = g.counter.as_ref().map(|c| c.report(crc, sync));
                g.finish(report, &mut pending);
            }
        }
        self.run_pending(pending);
        ok
    }

    /// The runner's state.
    pub fn state(&self) -> RunnerState {
        lock(&self.inner).state
    }

    /// The responder's LinkTestStatus from the last Ack (OK before any).
    pub fn status(&self) -> u8 {
        lock(&self.inner).status
    }

    /// The responder's LinkTestData tail limit from the last Ack.
    pub fn max_tail(&self) -> u16 {
        lock(&self.inner).max_tail
    }

    /// The finished session's result.
    pub fn result(&self) -> Option<LinkTestResult> {
        lock(&self.inner).result.clone()
    }

    /// True once every data frame this side sends went out (UPLINK, ECHO) or the side sends
    /// none (DOWNLINK).
    pub fn sending_done(&self) -> bool {
        lock(&self.inner).sender.as_ref().is_none_or(|s| s.done)
    }

    /// Data frames counted on this side so far (DOWNLINK, ECHO), None when it counts none.
    pub fn received(&self) -> Option<u32> {
        lock(&self.inner).counter.as_ref().map(|c| c.received)
    }
}
