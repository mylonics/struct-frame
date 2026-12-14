#!/usr/bin/env python3
"""The generated Rust crate builds and works without the standard library.

With ``default-features = false`` the crate is ``#![no_std]`` and needs only ``core`` and
``alloc``: messages, framing (writers, readers, every profile), system messages and the
``SystemNode`` heartbeat service. The ``std`` feature (on by default) adds the SDK, the
latency probe and link tests. These tests

* check the crate with ``std`` off on the host (any use of ``std`` fails to compile),
* build it for bare-metal targets that are installed (``SF_RUST_NO_STD_TARGETS`` names
  them explicitly, e.g. in CI), and
* run a program against the ``no_std`` build: frames round-trip on every profile and two
  nodes exchange heartbeats.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_utils import REPO_ROOT, run_generator

SCHEMAS = [
    REPO_ROOT / "tests" / "proto" / "test_messages.sf",
    REPO_ROOT / "examples" / "package_ids" / "fleet.sf",
    REPO_ROOT / "examples" / "basic" / "hello.sf",
]
# Targets without std, checked when installed (rustup target add ...).
BARE_METAL = ["thumbv7em-none-eabihf", "thumbv6m-none-eabi", "riscv32imac-unknown-none-elf",
              "wasm32-unknown-unknown"]


def _cargo() -> str:
    cargo = shutil.which("cargo")
    if cargo is None:
        if "rust" in {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",")}:
            pytest.fail("rust required (SF_REQUIRE_LANGS) but cargo is not installed")
        pytest.skip("cargo not installed")
    return cargo


def _run(cmd, cwd: Path, target_dir: Path, timeout=900) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, timeout=timeout,
                          env=dict(os.environ, CARGO_TARGET_DIR=str(target_dir)))


@pytest.fixture(scope="module")
def crate(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("no_std") / "rust"
    for schema in SCHEMAS:
        r = run_generator(schema, "--lang", "rust", "--rust-path", str(out), "--force")
        assert r.returncode == 0, r.stdout + r.stderr
    return out


def test_cargo_toml_declares_the_std_feature(crate):
    toml = (crate / "Cargo.toml").read_text(encoding="utf-8")
    assert '[features]\ndefault = ["std"]\nstd = []' in toml
    lib = (crate / "lib.rs").read_text(encoding="utf-8")
    assert '#![cfg_attr(not(feature = "std"), no_std)]' in lib


def test_checks_without_std(crate):
    cargo = _cargo()
    r = _run([cargo, "check", "--lib", "--no-default-features"], crate, crate.parent / "target")
    assert r.returncode == 0, r.stdout + r.stderr


def _installed_targets() -> set[str]:
    rustup = shutil.which("rustup")
    if rustup is None:
        return set()
    r = subprocess.run([rustup, "target", "list", "--installed"], capture_output=True, text=True, timeout=60)
    return set(r.stdout.split()) if r.returncode == 0 else set()


@pytest.mark.parametrize("target", BARE_METAL)
def test_builds_for_bare_metal_target(crate, target):
    cargo = _cargo()
    wanted = {t.strip() for t in os.environ.get("SF_RUST_NO_STD_TARGETS", "").split(",") if t.strip()}
    if target not in _installed_targets():
        if target in wanted:
            pytest.fail(f"{target} required (SF_RUST_NO_STD_TARGETS) but not installed")
        pytest.skip(f"rust target {target} not installed (rustup target add {target})")
    r = _run([cargo, "build", "--lib", "--release", "--no-default-features", "--target", target], crate,
             crate.parent / "target")
    assert r.returncode == 0, r.stdout + r.stderr


NO_STD_PROGRAM = r"""
// Runs against the crate built with default-features = false. The program itself uses std
// (printing, Rc); the library does not.
use std::cell::RefCell;
use std::rc::Rc;

use struct_frame_sdk::hello::{Heartbeat, Pose, VehicleType};
use struct_frame_sdk::prelude::*;
use struct_frame_sdk::system_node::{HeartbeatConfig, NodeConfig, SystemNode};

fn main() {
    let profiles = [PROFILE_STANDARD_CONFIG, PROFILE_SENSOR_CONFIG, PROFILE_IPC_CONFIG,
                    PROFILE_BULK_CONFIG, PROFILE_NETWORK_CONFIG];
    for config in profiles {
        let mut writer = BufferWriter::new(config, 256);
        writer.write(&Pose { pitch: 100.0, yaw_rate: -1.5, sample: 4883 });
        writer.write(&Heartbeat { id: 23, r#type: VehicleType::QUADCOPTER });
        let mut reader = AccumulatingReader::with_message_info(config, 1024, struct_frame_sdk::get_message_info);
        // Byte by byte, as from a UART.
        let mut frames = Vec::new();
        for b in writer.data() {
            reader.add_data(std::slice::from_ref(b));
            frames.extend(reader.frames().filter(|f| f.valid));
        }
        assert_eq!(frames.len(), 2, "two frames");
        let pose = Pose::deserialize(&frames[0]).expect("pose");
        assert_eq!((pose.pitch, pose.yaw_rate, pose.sample), (100.0, -1.5, 4883));
        let hb = Heartbeat::deserialize(&frames[1]).expect("heartbeat");
        assert_eq!((hb.id, hb.r#type as u8), (23, VehicleType::QUADCOPTER as u8));
    }

    // Two nodes: a sends heartbeats, b hears them.
    let wire = Rc::new(RefCell::new(Vec::<u8>::new()));
    let sink = wire.clone();
    let mut a = SystemNode::new(
        PROFILE_NETWORK_CONFIG, struct_frame_sdk::get_message_info,
        move |frame: &[u8]| { sink.borrow_mut().extend_from_slice(frame); true },
        NodeConfig {
            sys_id: 1, comp_id: 1, wire_hash: struct_frame_sdk::WIRE_HASH,
            heartbeat: HeartbeatConfig { enabled: true, interval_ms: 100, ..Default::default() },
            ..Default::default()
        });
    let mut b = SystemNode::new(
        PROFILE_NETWORK_CONFIG, struct_frame_sdk::get_message_info, |_: &[u8]| true,
        NodeConfig { sys_id: 2, comp_id: 1, wire_hash: struct_frame_sdk::WIRE_HASH, ..Default::default() });
    for now in [0u32, 100, 200] {
        a.poll(now);
        let bytes = std::mem::take(&mut *wire.borrow_mut());
        assert!(!bytes.is_empty(), "a heartbeat at {now}");
        assert!(b.feed(&bytes, now).is_empty(), "system frames are not application frames");
    }
    let peer = &b.peers()[0];
    assert_eq!((b.peers().len(), peer.sys_id, peer.up, peer.counter), (1, 1, true, 2));
    assert_eq!(peer.wire_hash, struct_frame_sdk::WIRE_HASH);
    println!("ok");
}
"""


def test_no_std_build_round_trips_and_runs_a_node(crate, tmp_path):
    cargo = _cargo()
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / "Cargo.toml").write_text(
        '[package]\nname = "no_std_check"\nversion = "0.1.0"\nedition = "2021"\n\n'
        f'[dependencies]\nstruct_frame_sdk = {{ path = "{crate.as_posix()}", default-features = false }}\n',
        encoding="utf-8")
    (app / "src" / "main.rs").write_text(NO_STD_PROGRAM, encoding="utf-8")
    r = _run([cargo, "run", "-q"], app, tmp_path / "target")
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == "ok"
    # The library really was built without std: its SDK module is absent.
    probe = app / "src" / "main.rs"
    probe.write_text("use struct_frame_sdk::struct_frame_sdk::StructFrameSdk;\nfn main() {}\n", encoding="utf-8")
    r = _run([cargo, "check", "-q"], app, tmp_path / "target")
    assert r.returncode != 0 and "struct_frame_sdk" in r.stderr, r.stdout + r.stderr
