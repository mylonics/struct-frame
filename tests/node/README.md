# Node drivers

Every runtime's `SystemNode` replays the same scripts and must print the same transcript as the
Python reference (`tests/test_node_cross_lang.py`). The node's behaviour is specified in
conformance § 9.5; this page specifies the scripts and transcripts.

- `scripts.py` defines the scenarios with readable helpers and expands them into raw scripts
  (`python tests/node/scripts.py --write`); the expanded scripts are committed in `scripts/`.
- `drivers/` holds one driver per language. A driver reads a script on stdin and writes the
  transcript on stdout.

## Script

One command per line; `#` starts a comment; blank lines are ignored. Numbers are decimal or
`0x` hex. `profile`, `node` and `heartbeat` configure the node and must come before the other
commands; the node is created at the first other command (or at the end of the script).

| Command | Meaning |
|---|---|
| `profile <name>` | `standard`, `sensor`, `ipc`, `bulk` or `network` (default `standard`) |
| `node sys=<n> comp=<n> wire_hash=<n>` | Node identity (each key optional, default 0) |
| `heartbeat interval=<ms> k=<n> stats_every=<n> node_type=<n> max_peers=<n> enabled=<0/1>` | Heartbeat settings; each key optional (defaults 1000, 3, 0, 0, 16, 1). Without this line sending is off and the defaults apply. |
| `state <n>` | Set the node's state (the `state` field of its heartbeats) |
| `feed <now_ms> <hex>` | Feed bytes at a time; prints `app` lines for completed application frames |
| `poll <now_ms>` | Run the node's timers |
| `writefail <n>` | The next n writes return "would block" |
| `send <msg_id> <hex payload>` | Send an application message (ids and magic below) |
| `peers` | Print the peer table |

Application messages use the stream-driver table (`tests/fuzz/corpus.py`): id → (size, magic1,
magic2) = 1 → (8, 11, 22), 2 → (32, 33, 44), 3 → (100, 55, 66), 4 → (1, 77, 88),
5 → (200, 99, 111). The node's reader gets this table as its message info and a 2048-byte
buffer, and is fed with buffer-mode `add_data` (chunk invariant, so feed boundaries do not
matter).

## Transcript

One line per item, in the order things happen; integers in decimal unless shown otherwise:

| Line | When |
|---|---|
| `tx <hex>` | the node wrote a frame |
| `blocked <hex>` | the node tried to write a frame and the write returned "would block" |
| `app <msg_id> <hex payload>` | `feed` completed an application frame |
| `event peer_up <sys> <comp>` | |
| `event peer_down <sys> <comp>` | |
| `event restart <sys> <comp> <counter> <uptime_ms>` | values from the heartbeat that showed the restart |
| `event state_change <sys> <comp> <old> <new>` | |
| `event schema_mismatch <sys> <comp> 0x<their hash, 8 hex digits>` | |
| `event link_stats <sys> <comp> <rx_bytes> <tx_bytes> <rx_frames> <tx_frames> <crc_failures> <sync_recoveries> <seq_gaps> <len_errors>` | |
| `peer <sys> <comp> <up 0/1> <counter> <uptime_ms> <interval_ms> <state> 0x<wire_hash> <node_type> <flags> <lost> <last_ms>` | one per peer for `peers`, in the order the peers were first heard |
| `diag <crc_failures> <len_errors> <seq_gaps> <system_frames> <system_rejected> <rx_frames> <rx_bytes> <tx_frames> <tx_bytes> <peers_dropped>` | once, at the end |

`sync_recoveries` and `failed_bytes` are left out of `diag`: runtimes may resync malformed input
in different steps (see conformance § 9.2). They still appear inside `LinkStats` frames, so
scripts keep malformed input to cases every runtime counts alike.
