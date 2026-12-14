#!/usr/bin/env python3
"""The PC side: the Python SDK over UDP with a heartbeat node.

    struct-frame examples/device_to_pc/rover.sf --build-py --py-path out/py --sdk
    PYTHONPATH=out/py python examples/device_to_pc/pc.py 9000 9001   # listen on 9000, device on 9001

It waits for the device's heartbeat (peer_up), prints its telemetry, sends one SetMode(DRIVE)
command and exits 0 once telemetry reports DRIVE, or 1 after 15 seconds.
"""
import sys
import threading

from structframe import WIRE_HASH, rover
from structframe.frame_profiles import PROFILE_NETWORK_CONFIG
from structframe.struct_frame_sdk import SdkNodeConfig, StructFrameSdk, StructFrameSdkConfig
from structframe.struct_frame_sdk.udp_transport import UdpTransport, UdpTransportConfig
from structframe.system_node import HeartbeatConfig


def main(listen_port: int, device_port: int) -> int:
    transport = UdpTransport(UdpTransportConfig(local_address="127.0.0.1", local_port=listen_port,
                                                remote_host="127.0.0.1", remote_port=device_port))
    sdk = StructFrameSdk(StructFrameSdkConfig(
        transport=transport,
        profile=PROFILE_NETWORK_CONFIG,
        get_message_info=rover.get_message_info,
        # System id 1 (the device is 2). The node answers the device's heartbeats and pings and
        # reports peers coming and going; telemetry and commands share its sequence numbers.
        node=SdkNodeConfig(sys_id=1, comp_id=1, wire_hash=WIRE_HASH,
                           heartbeat=HeartbeatConfig(enabled=True, interval_ms=200)),
    ))
    sdk.register_codec(rover.Status)

    device_up = threading.Event()
    driving = threading.Event()
    commanded = []

    def on_peer_up(peer):
        print(f"pc: device is up (sys {peer.sys_id} comp {peer.comp_id})", flush=True)
        device_up.set()

    def on_status(status: rover.Status, _msg_id: int):
        mode = rover.Mode(status.mode).name
        print(f"pc: status uptime={status.uptime_ms} ms battery={status.battery_v:.3f} V mode={mode}",
              flush=True)
        if device_up.is_set() and not commanded:
            commanded.append(True)
            print("pc: sending SetMode(DRIVE)", flush=True)
            sdk.send(rover.SetMode(mode=rover.Mode.DRIVE))
        if status.mode == rover.Mode.DRIVE:
            driving.set()

    sdk.node.events.on_peer_up = on_peer_up
    sdk.subscribe(rover.Status.MSG_ID, on_status)
    with sdk:  # connects the transport and starts the node's timer thread
        if not driving.wait(timeout=15):
            print("pc: timed out", flush=True)
            return 1
    print("pc: device is driving", flush=True)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: pc.py <listen_port> <device_port>")
    sys.exit(main(int(sys.argv[1]), int(sys.argv[2])))
