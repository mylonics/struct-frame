#!/usr/bin/env python3
"""System messages: the wire format and the Python runtime.

A system message is an ordinary frame of the active profile whose message id is 0 (and whose
package id is 0 on profiles that have one). Its payload starts with the system message id::

    <profile header, MSG_ID = 0> [SYS_MSG_ID] fixed fields [tail] <profile CRC, if any>

The length field counts the whole payload (1 + fixed + tail). The CRC is the profile's
Fletcher-16 with the *system message's* magic bytes mixed in at the end. Sequence, system and
component ids are the profile's own header fields. On length-less profiles (Minimal) only
messages without a tail can be sent; a reader sizes them from SYS_MSG_ID.

Readers hide system messages by default (counting them in ``cnt_system_frames``) and drop an
id-0 frame whose SYS_MSG_ID is unknown or whose length does not fit it
(``cnt_system_rejected``).

The known-answer frames here are built from that description alone; the other six runtimes
are checked against the same frames in ``test_system_frames_runtimes.py``.
"""
from __future__ import annotations

import importlib.util
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from test_known_answer import BOILERPLATE, fletcher16

# --------------------------------------------------------------------------- the spec

# Wire layout of the system messages the vectors use: (system message id, struct format of the
# fixed fields in wire order, (magic1, magic2), field names). This is the sf_system.sf contract;
# test_layout_matches_the_builtin_schema keeps it honest.
LAYOUT = {
    "Heartbeat": (0x01, "<IIIHBBBB", (58, 250),
                  ("uptime_ms", "counter", "wire_hash", "interval_ms", "protocol_version",
                   "node_type", "state", "flags")),
    "Ping": (0x10, "<QIBB", (28, 82), ("t_send_us", "seq", "target_sys", "target_comp")),
    "Pong": (0x11, "<QIH", (25, 56), ("t_send_us", "seq", "max_tail")),
    "RpcRequest": (0x30, "<HHBBBB", (31, 99),
                   ("call_id", "payload_id", "payload_magic1", "payload_magic2", "target_sys",
                    "target_comp")),
    "LinkTestStop": (0x23, "<B", (2, 2), ("test_id",)),
}

TAIL_MESSAGES = ("Ping", "Pong", "LinkTestData", "RpcRequest", "RpcResponse")
MAX_TAIL = 1024

# Frame layout of the profiles the vectors use: (start bytes, has SEQ/SYS/COMP, length bytes
# (0 = no length field and no CRC), has a package byte). tiny_default is a custom profile:
# a Tiny header (start byte 0x71) with the Default payload.
PROFILE_LAYOUT = {
    "standard": (b"\x90\x71", False, 1, False),
    "tiny_default": (b"\x71", False, 1, False),
    "sensor": (b"\x70", False, 0, False),
    "ipc": (b"", False, 0, False),
    "bulk": (b"\x90\x74", False, 2, True),
    "network": (b"\x90\x78", True, 2, True),
}


@dataclass(frozen=True)
class SysVector:
    profile: str          # a PROFILE_LAYOUT key
    message: str          # a LAYOUT key
    fields: tuple         # fixed-field values in wire order
    tail: bytes = b""
    seq: int = 0          # passed to the encoder; only profiles with SEQ/SYS/COMP carry them
    sys_id: int = 0
    comp_id: int = 0

    def header_ids(self):
        """(seq, sys, comp) a reader reports for this frame."""
        has_ids = PROFILE_LAYOUT[self.profile][1]
        return (self.seq, self.sys_id, self.comp_id) if has_ids else (0, 0, 0)


def spec_payload(v: SysVector) -> bytes:
    """The payload after the SYS_MSG_ID byte: fixed fields and tail."""
    _msg_id, fmt, _magic, _names = LAYOUT[v.message]
    return struct.pack(fmt, *v.fields) + v.tail


def spec_frame(v: SysVector) -> bytes:
    """Encode ``v`` straight from the format description (no runtime code)."""
    msg_id, _fmt, (magic1, magic2), _names = LAYOUT[v.message]
    payload = bytes([msg_id]) + spec_payload(v)
    start, has_ids, length_bytes, has_pkg = PROFILE_LAYOUT[v.profile]
    body = bytes([v.seq, v.sys_id, v.comp_id]) if has_ids else b""
    if length_bytes:
        body += len(payload).to_bytes(length_bytes, "little")
    body += (b"\x00" if has_pkg else b"") + b"\x00" + payload
    return start + body + (fletcher16(body, magic1, magic2) if length_bytes else b"")


# Hand-computed: LinkTestStop{test_id=3} on Standard (Basic + Default). Fletcher over
# 02 00 23 03 (length, message id 0, SYS_MSG_ID, test_id) then the magic 02 02 gives 2C A7.
HAND_COMPUTED = bytes.fromhex("9071" "02" "00" "23" "03" "2CA7")

VECTORS = [
    # seq/sys/comp are given to the encoder but Standard has no field for them.
    SysVector("standard", "Heartbeat", (1234, 5, 0xDEADBEEF, 1000, 1, 0, 0, 0), seq=7, sys_id=4, comp_id=5),
    SysVector("tiny_default", "Ping", (0x0102030405060708, 9, 3, 4), tail=bytes([0xAA, 0xBB, 0xCC])),
    SysVector("sensor", "Heartbeat", (0xFFFFFFFF, 1, 0, 250, 1, 2, 1, 6)),
    SysVector("ipc", "Heartbeat", (60000, 2, 0x01020304, 100, 1, 0, 1, 0)),
    SysVector("bulk", "RpcRequest", (0x1234, 0x0102, 0x11, 0x22, 1, 2), tail=bytes(range(10))),
    SysVector("network", "Ping", (99, 0xFFFFFFFF, 0, 0), tail=b"\x01", seq=255, sys_id=6, comp_id=7),
    SysVector("network", "LinkTestStop", (3,), seq=1, sys_id=2, comp_id=3),
]
EXPECTED = [spec_frame(v) for v in VECTORS]


def test_spec_encoder_matches_hand_computed_frame():
    assert spec_frame(SysVector("standard", "LinkTestStop", (3,))) == HAND_COMPUTED


def test_system_message_is_an_id_zero_frame_of_the_profile():
    """The same system message differs between profiles only in the profile's own framing."""
    tiny = spec_frame(SysVector("tiny_default", "Ping", (1, 2, 3, 4), tail=b"xy"))
    basic = spec_frame(SysVector("standard", "Ping", (1, 2, 3, 4), tail=b"xy"))
    assert basic[:2] == b"\x90\x71" and tiny[:1] == b"\x71" and basic[2:] == tiny[1:]
    assert basic[3] == 0 and basic[4] == 0x10            # MSG_ID 0, then SYS_MSG_ID
    ipc = spec_frame(SysVector("ipc", "LinkTestStop", (9,)))
    assert ipc == bytes([0x00, 0x23, 9])


# --------------------------------------------------------------------------- the Python runtime

_RUNTIME = ("frame_base", "frame_headers", "payload_types", "frame_profiles", "sf_system", "system_frames")


@pytest.fixture(scope="module")
def rt():
    """The Python boilerplate runtime (not generated code), loaded as flat modules."""
    saved = {name: sys.modules.get(name) for name in _RUNTIME}
    added = str(BOILERPLATE / "py")
    sys.path.insert(0, added)
    try:
        for name in _RUNTIME:
            sys.modules.pop(name, None)
        for name in _RUNTIME:
            if name in sys.modules:
                continue  # imported by an earlier module (frame_profiles imports system_frames)
            spec = importlib.util.spec_from_file_location(name, BOILERPLATE / "py" / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
        mods = {name: sys.modules[name] for name in _RUNTIME}
    finally:
        sys.path.remove(added)
    yield type("Runtime", (), mods)
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


PROFILES = {"standard": "PROFILE_STANDARD_CONFIG", "sensor": "PROFILE_SENSOR_CONFIG",
            "bulk": "PROFILE_BULK_CONFIG", "network": "PROFILE_NETWORK_CONFIG",
            "ipc": "PROFILE_IPC_CONFIG"}


def _config(rt, profile):
    fp = rt.frame_profiles
    if profile == "tiny_default":
        return fp.create_custom_config(rt.frame_headers.HEADER_TINY_CONFIG,
                                       rt.payload_types.PAYLOAD_DEFAULT_CONFIG, "TinyDefault")
    return getattr(fp, PROFILES[profile])


def _message(rt, v: SysVector):
    cls = getattr(rt.sf_system, v.message)
    names = LAYOUT[v.message][3]
    return cls(**dict(zip(names, v.fields)))


def test_layout_matches_the_builtin_schema(rt):
    for name, (msg_id, fmt, (magic1, magic2), names) in LAYOUT.items():
        cls = getattr(rt.sf_system, name)
        assert (cls.MSG_ID, cls.MAGIC1, cls.MAGIC2) == (msg_id, magic1, magic2), name
        assert cls.MAX_SIZE == struct.calcsize(fmt), name


def test_tail_messages_match_the_builtin_list(rt):
    from struct_frame import builtin
    assert tuple(builtin.TAIL_MESSAGES) == TAIL_MESSAGES
    want = {getattr(rt.sf_system, name).MSG_ID for name in TAIL_MESSAGES}
    assert set(rt.system_frames.TAIL_MESSAGES) == want
    assert rt.system_frames.MAX_TAIL == MAX_TAIL
    assert builtin.SYSTEM_MSG_ID == rt.system_frames.SYSTEM_MSG_ID == 0


@pytest.mark.parametrize("index", range(len(VECTORS)))
def test_python_runtime_encodes_spec_frames(rt, index):
    v = VECTORS[index]
    frame = rt.system_frames.encode(_config(rt, v.profile), _message(rt, v), tail=v.tail, seq=v.seq,
                                    sys_id=v.sys_id, comp_id=v.comp_id)
    assert frame == EXPECTED[index]


@pytest.mark.parametrize("index", range(len(VECTORS)))
@pytest.mark.parametrize("mode", ["buffer", "stream", "buffer_reader"])
def test_python_runtime_decodes_spec_frames(rt, index, mode):
    v = VECTORS[index]
    fp = rt.frame_profiles
    config = _config(rt, v.profile)
    if mode == "buffer_reader":
        result = fp.BufferReader(config, EXPECTED[index], deliver_system_frames=True).next()
    else:
        reader = fp.AccumulatingReader(config, deliver_system_frames=True)
        if mode == "buffer":
            reader.add_data(EXPECTED[index])
            result = reader.next()
        else:
            for byte in EXPECTED[index]:
                result = reader.push_byte(byte)
    assert result.valid and result.is_system
    assert (result.msg_id, result.sequence, result.system_id, result.component_id, result.package_id) == \
        (LAYOUT[v.message][0], *v.header_ids(), 0)
    assert bytes(result.msg_data) == spec_payload(v) and result.msg_len == len(spec_payload(v))
    assert result.frame_size == len(EXPECTED[index])
    message, tail = rt.system_frames.decode(result)
    assert type(message).__name__ == v.message
    assert tuple(getattr(message, n) for n in LAYOUT[v.message][3]) == v.fields
    assert tail == v.tail


# --------------------------------------------------------------------------- mixed streams

USER_SIZES = {1: 3, 2: 5}


def _user_info(rt):
    def info(msg_id):
        size = USER_SIZES.get(msg_id & 0xFF) if msg_id >> 8 in (0, 1) else None
        if size is None:
            return None
        return rt.frame_profiles.MessageInfo(size=size, magic1=7, magic2=9, base_size=size, min_size=size)
    return info


@dataclass
class Item:
    user: bool
    msg_id: int
    data: bytes
    tail: bytes = b""
    seq: int = 0
    offset: int = 0       # where the frame starts in the stream


def _user_frame(rt, config, msg_id, data, seq):
    pkg = 0x0100 if config.payload.has_package_id else 0

    class Message:
        MSG_ID = pkg | msg_id
        MAGIC1 = 7
        MAGIC2 = 9

        def serialize(self):
            return data

    return rt.frame_profiles.encode_message(config, Message(), seq=seq, sys_id=1, comp_id=2)


def _mixed_stream(rt, config, garbage=b"\x13\x37"):
    """garbage, user, Heartbeat, user, Ping+tail (LinkTestStop without a length field), user
    -- and the expected items. All frames share one sequence counter."""
    sf = rt.sf_system
    hb = sf.Heartbeat(uptime_ms=1234, counter=5, wire_hash=0xDEADBEEF, interval_ms=1000, protocol_version=1)
    if config.has_length:
        second, second_tail = sf.Ping(t_send_us=99, seq=3), bytes(range(1, 8))
    else:
        second, second_tail = sf.LinkTestStop(test_id=7), b""
    items = [
        Item(True, 1, bytes([1, 2, 3])),
        Item(False, sf.Heartbeat.MSG_ID, hb.serialize()),
        Item(True, 2, bytes([9, 8, 7, 6, 5])),
        Item(False, type(second).MSG_ID, second.serialize(), tail=second_tail),
        Item(True, 1, bytes([4, 5, 6])),
    ]
    has_ids = config.payload.has_sequence
    out = bytearray(garbage)
    for seq, (item, msg) in enumerate(zip(items, [None, hb, None, second, None])):
        item.offset = len(out)
        item.seq = seq if has_ids else 0
        if item.user:
            out += _user_frame(rt, config, item.msg_id, item.data, seq)
        else:
            out += rt.system_frames.encode(config, msg, tail=item.tail, seq=seq, sys_id=4, comp_id=5)
    return bytes(out), items


def _drain(rt, config, data, mode, deliver, buffer_size=1100):
    fp = rt.frame_profiles
    info = _user_info(rt)
    frames = []
    if mode == "buffer_reader":
        reader = fp.BufferReader(config, data, get_message_info=info, deliver_system_frames=deliver)
        while (f := reader.try_next()) is not None:
            if f.valid:
                frames.append((f, bytes(f.msg_data[:f.msg_len])))
        return frames, None
    reader = fp.AccumulatingReader(config, get_message_info=info, buffer_size=buffer_size,
                                   deliver_system_frames=deliver)
    if mode == "stream":
        for byte in data:
            f = reader.push_byte(byte)
            if f.valid:
                frames.append((f, bytes(f.msg_data[:f.msg_len])))
    else:
        chunk = len(data) if mode == "whole" else int(mode.split("_")[1])
        for i in range(0, len(data), chunk):
            reader.add_data(data[i:i + chunk])
            while (f := reader.try_next()) is not None:
                if f.valid:
                    frames.append((f, bytes(f.msg_data[:f.msg_len])))
    return frames, reader.diagnostics


def _check_frames(rt, config, frames, items, deliver):
    want = [i for i in items if i.user or deliver]
    assert len(frames) == len(want)
    has_ids = config.payload.has_system_id
    for (f, data), item in zip(frames, want):
        if item.user:
            assert not f.is_system and (f.msg_id & 0xFF) == item.msg_id and data == item.data
        else:
            assert f.is_system and f.msg_id == item.msg_id and data == item.data + item.tail
            assert (f.sequence, f.system_id, f.component_id) == ((item.seq, 4, 5) if has_ids else (0, 0, 0))
            _message, tail = rt.system_frames.decode(f)
            assert tail == item.tail


MODES = ["buffer_reader", "chunk_1", "chunk_3", "chunk_7", "whole", "stream"]
ALL_PROFILES = ["standard", "tiny_default", "sensor", "ipc", "bulk", "network"]
LENGTH_PROFILES = ["standard", "tiny_default", "bulk", "network"]


@pytest.mark.parametrize("profile", ALL_PROFILES)
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("deliver", [False, True], ids=["hidden", "delivered"])
def test_system_messages_between_application_frames(rt, profile, mode, deliver):
    config = _config(rt, profile)
    data, items = _mixed_stream(rt, config, garbage=b"" if profile == "ipc" else b"\x13\x37")
    frames, diag = _drain(rt, config, data, mode, deliver)
    _check_frames(rt, config, frames, items, deliver)
    if diag is not None:
        assert diag.cnt_system_frames == 2
        assert diag.cnt_crc_failures == 0 and diag.cnt_seq_gaps == 0 and diag.cnt_system_rejected == 0
        assert diag.cnt_len_errors == 0


def _id0_frame(rt, config, payload, magic=(0, 0)):
    """An id-0 frame of a length profile with an arbitrary payload and CRC magic."""
    class Message:
        MSG_ID = 0
        MAGIC1, MAGIC2 = magic

        def serialize(self):
            return payload

    return rt.frame_profiles.encode_message(config, Message(), seq=0, sys_id=1, comp_id=2)


def _rejected_payload(rt, case):
    """An id-0 payload that a reader must drop as a rejected system message."""
    sf = rt.sf_system
    hb = sf.Heartbeat().serialize()
    if case == "empty":            # no SYS_MSG_ID at all
        return b""
    if case == "unknown_id":
        return bytes([0x7F]) + hb
    if case == "too_long":         # Heartbeat takes no tail
        return bytes([0x01]) + hb + b"\x00"
    if case == "too_short":        # below Heartbeat's fixed size
        return bytes([0x01]) + hb[:-1]
    if case == "tail_over_max":    # Ping with MAX_TAIL + 1 tail bytes
        return bytes([0x10]) + sf.Ping().serialize() + bytes(MAX_TAIL + 1)
    raise AssertionError(case)


@pytest.mark.parametrize("profile", ["standard", "bulk", "network"])
@pytest.mark.parametrize("case", ["empty", "unknown_id", "too_long", "too_short", "tail_over_max"])
@pytest.mark.parametrize("mode", ["buffer_reader", "chunk_1", "whole", "stream"])
def test_rejected_system_message_is_dropped_whole(rt, profile, case, mode):
    """The length field keeps the framing aligned: the frame is skipped, nothing after it is lost."""
    config = _config(rt, profile)
    payload = _rejected_payload(rt, case)
    if len(payload) > config.max_payload:
        pytest.skip("payload does not fit a 1-byte length")
    good = _user_frame(rt, config, 1, bytes([1, 2, 3]), 0)
    data = good + _id0_frame(rt, config, payload) + good
    frames, diag = _drain(rt, config, data, mode, deliver=True, buffer_size=2048)
    assert len(frames) == 2 and not any(f.is_system for f, _ in frames)
    if diag is not None:
        assert diag.cnt_system_rejected == 1 and diag.cnt_system_frames == 0
        assert diag.cnt_crc_failures == 0 and diag.cnt_len_errors == 0


@pytest.mark.parametrize("profile", ["sensor", "ipc"])
@pytest.mark.parametrize("mode", ["buffer_reader", "chunk_1", "whole", "stream"])
def test_rejected_system_message_on_a_length_less_profile_resyncs(rt, profile, mode):
    """Without a length field an unknown SYS_MSG_ID cannot be sized; it is handled like an
    unknown message id: the reader resyncs."""
    config = _config(rt, profile)
    start = bytes([config.computed_start_byte1()]) if config.num_start_bytes else b""
    good = _user_frame(rt, config, 1, bytes([1, 2, 3]), 0)
    data = good + start + bytes([0x00, 0x7F]) + good
    frames, diag = _drain(rt, config, data, mode, deliver=True)
    assert [(f.is_system, f.msg_id) for f, _ in frames] == [(False, 1), (False, 1)]
    if diag is not None:
        assert diag.cnt_system_rejected == 1 and diag.cnt_system_frames == 0


@pytest.mark.parametrize("profile", ["sensor", "ipc"])
@pytest.mark.parametrize("mode", ["buffer_reader", "chunk_1", "whole", "stream"])
def test_tail_messages_without_a_tail_work_on_length_less_profiles(rt, profile, mode):
    """Ping, Pong and the RPC envelopes are sized from SYS_MSG_ID like any other system
    message; only the tail is unavailable."""
    config = _config(rt, profile)
    sf, sysf = rt.sf_system, rt.system_frames
    msgs = [sf.Ping(t_send_us=5, seq=1), sf.Pong(seq=1, max_tail=0), sf.LinkTestData(seq=2),
            sf.RpcRequest(call_id=3), sf.RpcResponse(call_id=3)]
    data = b"".join(sysf.encode(config, m) for m in msgs)
    frames, diag = _drain(rt, config, data, mode, deliver=True)
    assert [f.msg_id for f, _ in frames] == [type(m).MSG_ID for m in msgs]
    assert [d for _, d in frames] == [m.serialize() for m in msgs]
    if diag is not None:
        assert diag.cnt_system_frames == 5 and diag.cnt_system_rejected == 0


@pytest.mark.parametrize("mode", ["chunk_1", "chunk_3", "whole", "stream"])
@pytest.mark.parametrize("profile", ["standard", "bulk", "network"])
def test_corrupt_system_message_is_a_crc_failure(rt, profile, mode):
    config = _config(rt, profile)
    good = _user_frame(rt, config, 1, bytes([1, 2, 3]), 0)
    bad = bytearray(rt.system_frames.encode(config, rt.sf_system.LinkTestStop(test_id=3)))
    bad[-3] ^= 0xFF
    frames, diag = _drain(rt, config, good + bytes(bad) + good, mode, deliver=True, buffer_size=256)
    assert len(frames) == 2
    assert diag.cnt_crc_failures == 1 and diag.cnt_system_frames == 0 and diag.cnt_system_rejected == 0


def test_message_zero_in_a_non_zero_package_is_an_application_id(rt):
    """Only package 0 / message 0 is a system message; 0x0100 takes the unknown-id path."""
    config = _config(rt, "bulk")

    class Message:
        MSG_ID = 0x0100
        MAGIC1 = MAGIC2 = 0

        def serialize(self):
            return bytes([0x01]) + rt.sf_system.Heartbeat().serialize()

    data = rt.frame_profiles.encode_message(config, Message())
    reader = rt.frame_profiles.AccumulatingReader(config, deliver_system_frames=True)
    reader.add_data(data)
    f = reader.next()
    # No message info: the CRC is checked with zero magic, as for any unknown id.
    assert f.valid and not f.is_system and f.msg_id == 0x0100
    assert reader.diagnostics.cnt_system_frames == 0 and reader.diagnostics.cnt_system_rejected == 0


@pytest.mark.parametrize("mode", ["chunk_1", "whole", "stream"])
def test_system_and_application_frames_share_one_sequence_space(rt, mode):
    """A Network sender numbers application and system frames from one counter, so a gap is
    found across both."""
    config = _config(rt, "network")
    stop = rt.sf_system.LinkTestStop(test_id=1)
    sysf = rt.system_frames
    data = (_user_frame(rt, config, 1, b"abc", 0)
            + sysf.encode(config, stop, seq=1)
            + _user_frame(rt, config, 1, b"abc", 2)
            + sysf.encode(config, stop, seq=3)
            + _user_frame(rt, config, 1, b"abc", 4))
    for deliver in (False, True):
        _frames, diag = _drain(rt, config, data, mode, deliver=deliver)
        assert diag.cnt_seq_gaps == 0 and diag.cnt_system_frames == 2
    # A lost system frame (seq 5) shows as a gap at the next application frame, and the
    # reverse.
    lost_sys = data + _user_frame(rt, config, 1, b"abc", 6)
    _frames, diag = _drain(rt, config, lost_sys, mode, deliver=False)
    assert diag.cnt_seq_gaps == 1
    lost_app = data + sysf.encode(config, stop, seq=6)
    _frames, diag = _drain(rt, config, lost_app, mode, deliver=False)
    assert diag.cnt_seq_gaps == 1 and diag.cnt_system_frames == 3


@pytest.mark.parametrize("profile,limit", [("standard", 255 - 1 - 14), ("tiny_default", 255 - 1 - 14),
                                           ("bulk", MAX_TAIL), ("network", MAX_TAIL)])
def test_largest_tail_round_trips(rt, profile, limit):
    config = _config(rt, profile)
    sysf = rt.system_frames
    assert sysf.tail_limit(config, rt.sf_system.Ping.MSG_ID) == limit
    tail = bytes(i & 0xFF for i in range(limit))
    frame = sysf.encode(config, rt.sf_system.Ping(seq=1), tail=tail)
    reader = rt.frame_profiles.AccumulatingReader(config, buffer_size=len(frame), deliver_system_frames=True)
    reader.add_data(frame)
    result = reader.next()
    assert result.valid and sysf.decode(result)[1] == tail
    with pytest.raises(ValueError):
        sysf.encode(config, rt.sf_system.Ping(), tail=tail + b"\x00")


def test_tail_limit_of_messages_and_profiles(rt):
    sf, sysf = rt.sf_system, rt.system_frames
    assert sysf.tail_limit(_config(rt, "standard"), sf.Heartbeat.MSG_ID) == 0
    assert sysf.tail_limit(_config(rt, "sensor"), sf.Ping.MSG_ID) == 0
    assert sysf.tail_limit(_config(rt, "ipc"), sf.Ping.MSG_ID) == 0
    # Pong (14 fixed bytes) and RpcRequest (8) on a 1-byte length.
    assert sysf.tail_limit(_config(rt, "standard"), sf.Pong.MSG_ID) == 240
    assert sysf.tail_limit(_config(rt, "standard"), sf.RpcRequest.MSG_ID) == 246


def test_encode_refuses_what_the_wire_cannot_carry(rt):
    sf, sysf = rt.sf_system, rt.system_frames
    for profile in ("sensor", "ipc"):
        with pytest.raises(ValueError):
            sysf.encode(_config(rt, profile), sf.Ping(), tail=b"x")             # no length field
        assert sysf.encode(_config(rt, profile), sf.Ping())                     # an empty tail is fine
    with pytest.raises(ValueError):
        sysf.encode(_config(rt, "standard"), sf.Heartbeat(), tail=b"x")         # takes no tail
    with pytest.raises(ValueError):
        sysf.encode(_config(rt, "bulk"), sf.Ping(), tail=bytes(MAX_TAIL + 1))   # over MAX_TAIL
    with pytest.raises(ValueError):
        sysf.encode(_config(rt, "standard"), sf.Ping(), tail=bytes(241))        # over 255 - 1 - 14

    class NotSystem:
        MSG_ID = 0x01

        def serialize(self):
            return b""

    with pytest.raises(ValueError):
        sysf.encode(_config(rt, "standard"), NotSystem())                        # unknown message


def test_conformance_page_lists_these_vectors():
    """The frames in the conformance page (section 9.3) are the frames built here."""
    from test_utils import REPO_ROOT
    page = (REPO_ROOT / "docs" / "src" / "content" / "docs" / "reference" / "conformance.md").read_text(encoding="utf-8")
    section = page.split("### 9.3 Test vectors", 1)[1].split("\n### ", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("| ") and "`" in line]
    listed = [bytes.fromhex(row.rstrip(" |").rsplit("`", 2)[1]) for row in rows]
    assert listed == [HAND_COMPUTED] + EXPECTED
