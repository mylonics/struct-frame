// Latency probe: round-trip times measured with Ping/Pong (conformance section 9.6).
//
// Every node answers Pings (`SystemNode::respond_to_ping`, on by default). A `LatencyProbe` on
// the measuring side sends Pings carrying its own microsecond clock and turns the Pongs into
// round-trip times. Like the node it is sans-IO: it reads time only from the `clock_us`
// callback you give it (u64 microseconds that do not wrap) and sends through the node.
//
//     let probe = LatencyProbe::new(&mut node, move || start.elapsed().as_micros() as u64,
//                                   LatencyProbeConfig { padding: 32, ..Default::default() })?;
//     probe.send(&mut node);    // repeat at your interval; feed the node as usual
//     probe.expire();           // count Pings that never got an answer
//     println!("{:?}", probe.report());
//
// The probe registers a `Pong` handler on the node; the probe and that handler share its state,
// so the probe can be kept (and cloned) next to the node, also on another thread.

use std::collections::BTreeMap;
use std::sync::{Arc, Mutex, MutexGuard};

use crate::frame_base::FrameMsgInfo;
use crate::sf_system::{Ping, Pong};
use crate::system_frames;
use crate::system_node::{NodeIo, SystemNode};

/// Statistics of a probe's round-trip times, in microseconds.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct LatencyReport {
    pub sent: u32,
    pub received: u32,
    pub lost: u32,
    pub late: u32,
    pub min_us: u64,
    pub max_us: u64,
    pub mean_us: f64,
    pub p50_us: u64,
    pub p95_us: u64,
    pub p99_us: u64,
    pub jitter_us: f64,
}

/// Nearest rank: the value at index `ceil(p/100 x n) - 1` of the ascending list (0 if empty).
pub fn percentile(sorted_rtts: &[u64], p: u32) -> u64 {
    if sorted_rtts.is_empty() {
        return 0;
    }
    let rank = (p as usize * sorted_rtts.len()).div_ceil(100);
    sorted_rtts[rank.max(1) - 1]
}

/// A `LatencyReport` from `(seq, rtt_us)` pairs. Jitter is the mean absolute difference of
/// consecutive round-trip times in sequence order.
pub fn summarize(rtts_by_seq: &[(u32, u64)], sent: u32, lost: u32, late: u32) -> LatencyReport {
    let mut pairs = rtts_by_seq.to_vec();
    pairs.sort_unstable();
    let in_order: Vec<u64> = pairs.iter().map(|&(_, rtt)| rtt).collect();
    let mut report = LatencyReport { sent, received: in_order.len() as u32, lost, late, ..Default::default() };
    if in_order.is_empty() {
        return report;
    }
    let mut ascending = in_order.clone();
    ascending.sort_unstable();
    report.min_us = ascending[0];
    report.max_us = ascending[ascending.len() - 1];
    report.mean_us = in_order.iter().map(|&r| r as u128).sum::<u128>() as f64 / in_order.len() as f64;
    report.p50_us = percentile(&ascending, 50);
    report.p95_us = percentile(&ascending, 95);
    report.p99_us = percentile(&ascending, 99);
    if in_order.len() > 1 {
        let total: u128 = in_order.windows(2).map(|w| w[0].abs_diff(w[1]) as u128).sum();
        report.jitter_us = total as f64 / (in_order.len() - 1) as f64;
    }
    report
}

/// Settings of a `LatencyProbe`.
#[derive(Debug, Clone, Copy)]
pub struct LatencyProbeConfig {
    /// `(sys, comp)` of the node that should answer; `(0, 0)` asks any node, and then a Pong
    /// from anyone counts.
    pub target: (u8, u8),
    /// Bytes carried in each Ping's tail and echoed in the Pong.
    pub padding: usize,
    /// A Ping still unanswered after this long is lost at the next `expire`.
    pub timeout_us: u64,
}

impl Default for LatencyProbeConfig {
    fn default() -> Self {
        LatencyProbeConfig { target: (0, 0), padding: 0, timeout_us: 1_000_000 }
    }
}

/// The padding asked of a `LatencyProbe` exceeds the node profile's Ping tail limit.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct PaddingTooLarge {
    pub padding: usize,
    pub limit: usize,
}

impl std::fmt::Display for PaddingTooLarge {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "padding of {} bytes exceeds the Ping tail limit ({})", self.padding, self.limit)
    }
}

impl std::error::Error for PaddingTooLarge {}

/// Microsecond clock of the probe and the link-test runner (u64, no wrap).
pub type ClockUs = Box<dyn FnMut() -> u64 + Send>;

/// Called for every matched Pong: `(seq, rtt_us)`.
pub type PongCallback = Box<dyn FnMut(u32, u64) + Send>;

struct ProbeState {
    clock_us: ClockUs,
    config: LatencyProbeConfig,
    padding: Vec<u8>,
    on_pong: Option<PongCallback>,
    seq: u32,
    outstanding: BTreeMap<u32, u64>,
    rtts: Vec<(u32, u64)>,
    sent: u32,
    lost: u32,
    late: u32,
}

/// Sends Pings through a node and measures the answers.
///
/// `padding` bytes ride in each Ping's tail and come back in the Pong (a responder whose
/// profile cannot carry them answers without). A Ping still unanswered after `timeout_us` is
/// lost at the next `expire`; its Pong, should it come, counts as late, as does a Pong for a
/// sequence number the probe never sent or already counted. Pongs from a node other than a
/// non-zero `target` are ignored.
#[derive(Clone)]
pub struct LatencyProbe {
    state: Arc<Mutex<ProbeState>>,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl LatencyProbe {
    /// A probe on `node` (it registers the node's `Pong` handler). Fails when `padding` is over
    /// the Ping tail limit of the node's profile.
    pub fn new<I: NodeIo>(
        node: &mut SystemNode<I>,
        clock_us: impl FnMut() -> u64 + Send + 'static,
        config: LatencyProbeConfig,
    ) -> Result<Self, PaddingTooLarge> {
        let limit = system_frames::tail_limit(node.config(), Ping::MSG_ID);
        if config.padding > limit {
            return Err(PaddingTooLarge { padding: config.padding, limit });
        }
        let state = Arc::new(Mutex::new(ProbeState {
            clock_us: Box::new(clock_us),
            config,
            padding: (0..config.padding).map(|i| i as u8).collect(),
            on_pong: None,
            seq: 0,
            outstanding: BTreeMap::new(),
            rtts: Vec::new(),
            sent: 0,
            lost: 0,
            late: 0,
        }));
        let shared = Arc::clone(&state);
        node.register(
            Pong::MSG_ID,
            0,
            Box::new(move |_node: &mut SystemNode<I>, frame: &FrameMsgInfo, _now_ms: u32| {
                Self::handle_pong(&shared, frame);
            }),
        );
        Ok(LatencyProbe { state })
    }

    /// Call `f(seq, rtt_us)` for every matched Pong (outside the probe's lock, so `f` may use
    /// a clone of the probe).
    pub fn set_on_pong(&self, f: impl FnMut(u32, u64) + Send + 'static) {
        lock(&self.state).on_pong = Some(Box::new(f));
    }

    fn handle_pong(state: &Mutex<ProbeState>, frame: &FrameMsgInfo) {
        let Some((pong, _tail)) = system_frames::decode::<Pong>(frame) else { return };
        let mut s = lock(state);
        if s.config.target != (0, 0) && (frame.system_id, frame.component_id) != s.config.target {
            return;
        }
        if s.outstanding.remove(&pong.seq).is_none() {
            s.late = s.late.wrapping_add(1);
            return;
        }
        let rtt = (s.clock_us)().saturating_sub(pong.t_send_us);
        s.rtts.push((pong.seq, rtt));
        let Some(mut callback) = s.on_pong.take() else { return };
        drop(s);
        callback(pong.seq, rtt);
        let mut s = lock(state);
        if s.on_pong.is_none() {
            s.on_pong = Some(callback);
        }
    }

    /// Send the next Ping. Returns false (using no sequence number) when the link would block.
    pub fn send<I: NodeIo>(&self, node: &mut SystemNode<I>) -> bool {
        let mut s = lock(&self.state);
        let now = (s.clock_us)();
        let seq = s.seq;
        let ping = Ping { t_send_us: now, seq, target_sys: s.config.target.0, target_comp: s.config.target.1 };
        // Recorded before sending (and the lock released): on an in-process link the Pong can
        // arrive inside the write.
        s.outstanding.insert(seq, now);
        s.sent = s.sent.wrapping_add(1);
        let padding = s.padding.clone();
        drop(s);
        let ok = node.send_system(&ping, &padding);
        let mut s = lock(&self.state);
        if !ok {
            s.outstanding.remove(&seq);
            s.sent = s.sent.wrapping_sub(1);
            return false;
        }
        s.seq = seq.wrapping_add(1);
        true
    }

    /// Count Pings older than `timeout_us` as lost; returns how many were lost now.
    pub fn expire(&self) -> u32 {
        let mut s = lock(&self.state);
        let now = (s.clock_us)();
        let timeout = s.config.timeout_us;
        let before = s.outstanding.len();
        s.outstanding.retain(|_, &mut t| now.saturating_sub(t) <= timeout);
        let expired = (before - s.outstanding.len()) as u32;
        s.lost = s.lost.wrapping_add(expired);
        expired
    }

    /// Pings sent and neither answered nor expired yet.
    pub fn outstanding(&self) -> usize {
        lock(&self.state).outstanding.len()
    }

    /// The statistics so far.
    pub fn report(&self) -> LatencyReport {
        let s = lock(&self.state);
        summarize(&s.rtts, s.sent, s.lost, s.late)
    }
}
