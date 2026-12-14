"""System messages: struct-frame's own messages (heartbeat, ping, link tests, RPC).

A system message is an ordinary frame of the active profile whose message id is 0 (and whose
package id is 0 on profiles that have one). The first payload byte is the system message id
(see ``sf_system.py``), followed by the message's fixed fields and an optional raw tail::

    <profile header, MSG_ID = 0> [SYS_MSG_ID] fixed fields [tail] <profile CRC, if any>

The length field, where the profile has one, counts the whole payload (1 + fixed + tail). The
CRC is the profile's Fletcher-16 with the *system message's* magic bytes mixed in, and the
sequence, system and component ids are the profile's own header fields, so system messages
share the sender's sequence space with its application frames.

Some system messages carry a raw *tail* after their fixed fields (ping padding, link-test
data, RPC payloads). A tail needs a length field: on length-less profiles (Minimal) every
system message is sent with an empty tail, and a reader sizes the frame from SYS_MSG_ID
(1 + fixed size).
"""

from typing import Optional

try:
    from .frame_profiles import MessageInfo, ProfileConfig, encode_message
    from . import sf_system
except ImportError:  # pragma: no cover - flat layout (tests import the runtime directly)
    from frame_profiles import MessageInfo, ProfileConfig, encode_message
    import sf_system

# Application message id that carries system messages. Schemas cannot declare it.
SYSTEM_MSG_ID = 0

# Largest tail accepted after a system message's fixed fields.
MAX_TAIL = sf_system.MAX_TAIL

# System messages that may carry a tail, by system message id.
TAIL_MESSAGES = frozenset({
    sf_system.Ping.MSG_ID,
    sf_system.Pong.MSG_ID,
    sf_system.LinkTestData.MSG_ID,
    sf_system.RpcRequest.MSG_ID,
    sf_system.RpcResponse.MSG_ID,
})

_MESSAGES = {cls.MSG_ID: cls for cls in (
    sf_system.Heartbeat, sf_system.LinkStats, sf_system.Ping, sf_system.Pong,
    sf_system.LinkTestStart, sf_system.LinkTestAck, sf_system.LinkTestData,
    sf_system.LinkTestStop, sf_system.LinkTestReport, sf_system.RpcRequest,
    sf_system.RpcResponse,
)}


def message_info(sys_msg_id: int) -> Optional[MessageInfo]:
    """Size limits and magic bytes of a system message (sizes exclude the SYS_MSG_ID byte).

    ``min_size`` is the fixed size; ``size`` also allows MAX_TAIL for the messages that take
    a tail.
    """
    cls = _MESSAGES.get(sys_msg_id)
    if cls is None:
        return None
    fixed = cls.MAX_SIZE
    largest = fixed + (MAX_TAIL if sys_msg_id in TAIL_MESSAGES else 0)
    return MessageInfo(size=largest, magic1=cls.MAGIC1, magic2=cls.MAGIC2, base_size=largest,
                       min_size=fixed)


def message_class(sys_msg_id: int):
    """The generated class of a system message id, or None."""
    return _MESSAGES.get(sys_msg_id)


def tail_limit(config: ProfileConfig, sys_msg_id: int) -> int:
    """Largest tail *config* can carry after system message *sys_msg_id* (0 when the message
    takes no tail or the profile has no length field)."""
    cls = _MESSAGES.get(sys_msg_id)
    max_payload = config.max_payload
    if cls is None or sys_msg_id not in TAIL_MESSAGES or max_payload is None:
        return 0
    return max(0, min(MAX_TAIL, max_payload - 1 - cls.MAX_SIZE))


class _Envelope:
    """The id-0 application message that carries a system message. The frame encoder reads
    the magic bytes from the class, so each system message gets a subclass (_ENVELOPES).
    Without BASE_SIZE the CRC is never extension-split."""
    MSG_ID = SYSTEM_MSG_ID

    def __init__(self, payload: bytes):
        self._payload = payload

    def serialize(self) -> bytes:
        return self._payload


_ENVELOPES = {msg_id: type(f"{cls.__name__}Envelope", (_Envelope,), {"MAGIC1": cls.MAGIC1, "MAGIC2": cls.MAGIC2})
              for msg_id, cls in _MESSAGES.items()}


def encode(config: ProfileConfig, message, tail: bytes = b"", seq: int = 0, sys_id: int = 0,
           comp_id: int = 0) -> bytes:
    """Encode a system message (and its tail) as an id-0 frame of *config*.

    Raises ValueError, never truncates, for an unknown message, a tail on a message that
    takes none or on a profile without a length field, and a tail over the profile's limit.
    """
    sys_msg_id = type(message).MSG_ID
    cls = _MESSAGES.get(sys_msg_id)
    if cls is None or not isinstance(message, cls):
        raise ValueError(f"{type(message).__name__} is not a system message")
    tail = bytes(tail)
    if tail:
        if sys_msg_id not in TAIL_MESSAGES:
            raise ValueError(f"{cls.__name__} does not take a tail")
        if not config.has_length:
            raise ValueError(f"profile {config.name} has no length field, so it cannot carry a tail")
        limit = tail_limit(config, sys_msg_id)
        if len(tail) > limit:
            raise ValueError(f"tail of {len(tail)} bytes exceeds the limit of {limit} for "
                             f"{cls.__name__} on {config.name}")
    payload = bytes((sys_msg_id,)) + message.serialize() + tail
    return encode_message(config, _ENVELOPES[sys_msg_id](payload), seq=seq, sys_id=sys_id,
                          comp_id=comp_id)


def decode(frame) -> tuple:
    """(message, tail) of a valid system message returned by a reader (``frame.is_system``)."""
    cls = _MESSAGES.get(frame.msg_id)
    if cls is None:
        raise ValueError(f"unknown system message id 0x{frame.msg_id:02X}")
    data = bytes(frame.msg_data[:frame.msg_len])
    return cls.deserialize(data[:cls.MAX_SIZE]), data[cls.MAX_SIZE:]
