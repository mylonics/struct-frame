#!/usr/bin/env python3
"""The Rust ``StructFrameSdk`` with and without its optional ``SystemNode`` (plan 6.8).

Two node-enabled SDKs talk over an in-memory link: heartbeats flow, ``peer_up`` /
``peer_down`` fire, application messages still reach their handlers, and ``send_via_node``
shares the node's transmit sequence with its heartbeats. Without a node the SDK behaves as
before (system messages hidden from handlers), and ``send`` carries seq / sys / comp.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

BOILERPLATE = Path(__file__).resolve().parents[1] / "src" / "struct_frame" / "boilerplate"

RUST_MAIN = r"""
use std::cell::RefCell;
use std::rc::Rc;
use std::sync::{Arc, Mutex};

use struct_frame_sdk::frame_base::{FrameMsgInfo, MessageInfo, StructFrameMessage};
use struct_frame_sdk::frame_profiles::{AccumulatingReader, PROFILE_NETWORK_CONFIG};
use struct_frame_sdk::struct_frame_sdk::{SendOptions, StructFrameSdk};
use struct_frame_sdk::system_node::{HeartbeatConfig, NodeConfig, NodeIo, Peer};

struct App([u8; 8]);

impl StructFrameMessage for App {
    const MSG_ID: u16 = 1;
    const MAX_SIZE: usize = 8;
    const MAGIC1: u8 = 11;
    const MAGIC2: u8 = 22;
    const IS_VARIABLE: bool = false;
    fn pack(&self, buf: &mut [u8]) -> usize { buf[..8].copy_from_slice(&self.0); 8 }
    fn pack_max_size(&self, buf: &mut [u8]) -> usize { self.pack(buf) }
    fn unpack(buf: &[u8]) -> Option<Self> { Some(App(buf.get(..8)?.try_into().ok()?)) }
}

fn get_info(id: u16) -> Option<MessageInfo> {
    if id == 1 { Some(MessageInfo::new(8, 11, 22)) } else { None }
}

/// One end of the in-memory link: written frames queue up in `wire`; events go to `events`.
struct Link {
    name: &'static str,
    wire: Rc<RefCell<Vec<u8>>>,
    events: Rc<RefCell<Vec<String>>>,
}

impl NodeIo for Link {
    fn write(&mut self, frame: &[u8]) -> bool {
        self.wire.borrow_mut().extend_from_slice(frame);
        true
    }
    fn on_peer_up(&mut self, p: &Peer) {
        self.events.borrow_mut().push(format!("{} peer_up {} {}", self.name, p.sys_id, p.comp_id));
    }
    fn on_peer_down(&mut self, p: &Peer) {
        self.events.borrow_mut().push(format!("{} peer_down {} {}", self.name, p.sys_id, p.comp_id));
    }
}

type Seen = Arc<Mutex<Vec<(u8, u8, Vec<u8>)>>>;

fn sdk(seen: &Seen) -> StructFrameSdk {
    let mut s = StructFrameSdk::new(AccumulatingReader::new(PROFILE_NETWORK_CONFIG, 2048), get_info);
    let seen = seen.clone();
    s.subscribe(App::MSG_ID, move |f: &FrameMsgInfo| {
        seen.lock().unwrap().push((f.sequence, f.system_id, f.msg_data.clone()));
    });
    s
}

fn deliver(wire: &Rc<RefCell<Vec<u8>>>, to: &mut StructFrameSdk, now_ms: u32) {
    let data: Vec<u8> = wire.borrow_mut().drain(..).collect();
    to.inject_data_at(&data, now_ms);
}

fn main() {
    let events = Rc::new(RefCell::new(Vec::new()));
    let (wire_a, wire_b) = (Rc::new(RefCell::new(Vec::new())), Rc::new(RefCell::new(Vec::new())));
    let (seen_a, seen_b): (Seen, Seen) = Default::default();
    let mut a = sdk(&seen_a);
    let mut b = sdk(&seen_b);
    let hb = HeartbeatConfig { enabled: true, interval_ms: 100, ..Default::default() };
    a.enable_node(NodeConfig { sys_id: 1, comp_id: 1, heartbeat: hb, ..Default::default() },
                  Link { name: "a", wire: wire_a.clone(), events: events.clone() });
    b.enable_node(NodeConfig { sys_id: 2, comp_id: 1, heartbeat: hb, ..Default::default() },
                  Link { name: "b", wire: wire_b.clone(), events: events.clone() });

    // Heartbeats flow both ways and each side sees the other come up.
    a.poll(0);
    b.poll(0);
    deliver(&wire_a, &mut b, 0);
    deliver(&wire_b, &mut a, 0);
    assert_eq!(*events.borrow(), vec!["b peer_up 1 1", "a peer_up 2 1"]);
    assert_eq!(b.node().unwrap().peers()[0].counter, 0);

    // Application messages still dispatch, and share the node's sequence (heartbeat 0, app 1,
    // heartbeat 2) and its system id.
    assert!(a.send_via_node(&App([1, 2, 3, 4, 5, 6, 7, 8])));
    a.poll(100);
    deliver(&wire_a, &mut b, 100);
    assert_eq!(*seen_b.lock().unwrap(), vec![(1, 1, vec![1, 2, 3, 4, 5, 6, 7, 8])]);
    assert_eq!(b.node().unwrap().peers()[0].counter, 1);
    let d = b.diagnostics();
    assert_eq!((d.cnt_valid_frames, d.cnt_system_frames, d.cnt_seq_gaps), (3, 2, 0));
    assert!(seen_a.lock().unwrap().is_empty());

    // b stops hearing a: down after 3 x 100 ms (strictly later).
    b.poll(400);
    assert_eq!(events.borrow().len(), 2);
    b.poll(401);
    assert_eq!(events.borrow().last().unwrap(), "b peer_down 1 1");

    // Without a node: unchanged behaviour; system messages are hidden from handlers and
    // `send` carries the header fields it is given.
    let seen_c: Seen = Default::default();
    let mut c = sdk(&seen_c);
    let mut raw = Vec::new();
    let r = c.send(&App([9; 8]), SendOptions { seq: Some(5), sys_id: Some(3), comp_id: Some(4) },
                   |f| { raw.extend_from_slice(f); f.len() });
    assert!(r.success && r.bytes_written == raw.len());
    a.poll(200);
    raw.extend(wire_a.borrow_mut().drain(..));
    c.inject_data(&raw);
    assert_eq!(*seen_c.lock().unwrap(), vec![(5, 3, vec![9; 8])]);
    let d = c.diagnostics();
    assert_eq!((d.cnt_valid_frames, d.cnt_system_frames), (2, 1));
    assert!(c.node().is_none() && !c.send_via_node(&App([0; 8])));
    println!("OK");
}
"""


def test_rust_sdk_node(tmp_path):
    cargo = shutil.which("cargo")
    if cargo is None:
        pytest.skip("cargo not installed")
    crate = tmp_path / "sdknode"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text(
        '[package]\nname = "sdknode"\nversion = "0.0.0"\nedition = "2021"\n\n'
        f'[lib]\nname = "struct_frame_sdk"\npath = "{(BOILERPLATE / "rust" / "lib.rs").as_posix()}"\n\n'
        '[features]\ndefault = ["std"]\nstd = []\n\n'
        '[[bin]]\nname = "sdknode"\npath = "src/main.rs"\n\n[workspace]\n', encoding="utf-8")
    (crate / "src" / "main.rs").write_text(RUST_MAIN, encoding="utf-8")
    run = subprocess.run([cargo, "run", "--quiet", "--manifest-path", str(crate / "Cargo.toml")],
                         capture_output=True, text=True, timeout=1500,
                         env=dict(os.environ, CARGO_TARGET_DIR=str(tmp_path / "target")))
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.strip() == "OK", run.stdout
