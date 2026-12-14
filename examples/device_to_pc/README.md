# Device to PC

A device and a PC talking over a link, with both sides' heartbeats:

- `device.c` is firmware-style C: no SDK, no heap. It runs an `sf_node_t`, which sends
  heartbeats, answers Pings and tracks the PC as a peer, streams `Status` telemetry every
  100 ms through the node, and obeys `SetMode` commands.
- `pc.py` uses the Python SDK: `UdpTransport`, a heartbeat node (`SdkNodeConfig`) and
  `subscribe`. It waits for the device's heartbeat, sends `SetMode(DRIVE)` and exits once
  telemetry reports DRIVE.

UDP on localhost stands in for the real link; on hardware the device's `udp_write` and
receive loop become UART or radio calls, and the PC swaps `UdpTransport` for
`SerialTransport`. Both use the Network profile, whose frames carry the sender's system and
component ids. `tests/test_examples.py::test_device_to_pc_over_udp` builds and runs the pair.

```bash
struct-frame examples/device_to_pc/rover.sf --build-c --c-path out/c
struct-frame examples/device_to_pc/rover.sf --build-py --py-path out/py --sdk
gcc -std=c11 -Iout/c examples/device_to_pc/device.c -o device       # Windows: add -lws2_32

./device 9001 9000 &                                                  # listen 9001, PC on 9000
PYTHONPATH=out/py python examples/device_to_pc/pc.py 9000 9001
```

```
pc: device is up (sys 2 comp 1)
pc: status uptime=15 ms battery=12.600 V mode=IDLE
pc: sending SetMode(DRIVE)
pc: status uptime=120 ms battery=12.599 V mode=DRIVE
pc: device is driving
```
