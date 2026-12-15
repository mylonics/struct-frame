/* SystemNode (C): one endpoint of a struct-frame link, with the heartbeat service and the
 * built-in Ping responder. */
/*
 * The node is sans-IO, header-only and allocates nothing. It owns an accumulating_reader_t
 * (system messages delivered), the transmit sequence counter and the node's (sys_id, comp_id);
 * the application gives it received bytes (sf_node_feed or sf_node_push_byte), drives its
 * timers (sf_node_poll) and supplies a write callback that returns false when the link would
 * block. The node never reads a clock: every call takes the time in milliseconds as a
 * uint32_t, and all time and counter arithmetic is wrap-safe (sf_u32_diff), so a free-running
 * 32-bit tick counter works.
 *
 * Application frames go to callbacks.on_frame (sf_node_feed) or are returned
 * (sf_node_push_byte); system messages go to the node's services. The heartbeat service sends
 * Heartbeat (and optionally LinkStats) every interval_ms once enabled, and tracks the
 * heartbeats of the peers it hears whether or not it sends its own. The Ping responder (on by
 * default, node->respond_to_ping) answers every Ping addressed to this node with a Pong; it
 * reads no clock. Other services (sf_link_test.h's responder, your own) plug in with
 * sf_node_register (a handler per system message, with capability bits for the heartbeat)
 * and sf_node_add_poller (a timer callback run by sf_node_poll after the heartbeat). The
 * behaviour is specified in conformance sections 9.5 and 9.6; every runtime implements it
 * identically (tests/test_node_cross_lang.py compares them).
 *
 * Storage, all provided by the caller:
 *   - the reader's internal buffer (holds a partial frame between feeds; at least the largest
 *     frame the node must receive),
 *   - the peer table (sf_peer_t[max_peers]; a new peer when it is full is counted in
 *     peers_dropped and ignored),
 *   - the sf_node_t itself, which embeds a transmit buffer of SF_NODE_TX_BUF bytes,
 *   - optionally a larger transmit buffer (sf_node_set_tx_buffer).
 *
 * Transmit buffer: SF_NODE_TX_BUF (default 64) fits every frame the node sends by itself
 * (Heartbeat, LinkStats) on every profile. sf_node_send and sf_node_send_system encode into
 * the node's transmit buffer and return false when the frame does not fit. For larger
 * application messages or system-message tails (Pong echoes of padded Pings, link-test data)
 * give the node a larger buffer with sf_node_set_tx_buffer (SF_NODE_TX_BUF_FOR_TAIL(n) bytes
 * fit any system message with an n-byte tail on every profile), define SF_NODE_TX_BUF larger
 * before including this header, or use sf_node_send_ext / sf_node_send_system_ext with a
 * scratch buffer of your own. The services never send a frame that does not fit: the Ping
 * responder then answers with an empty tail, and sf_node_tail_capacity() (the smaller of the
 * profile's tail limit and what the buffer holds) is the max_tail they advertise.
 *
 * Minimal use:
 *   static uint8_t rx_buf[512];
 *   static sf_peer_t peers[8];
 *   static sf_node_t node;
 *   sf_node_callbacks_t cb = sf_node_callbacks_empty();
 *   cb.write = uart_write; cb.on_frame = handle_frame; cb.on_peer_down = peer_lost;
 *   sf_node_init(&node, &PROFILE_STANDARD_CONFIG, my_get_message_info, rx_buf, sizeof rx_buf,
 *                peers, 8, &cb, 1, 1, MY_WIRE_HASH);
 *   node.heartbeat.enabled = true;
 *   ...  sf_node_feed(&node, bytes, n, now_ms);   sf_node_poll(&node, now_ms);
 *
 * The node needs system messages: it cannot be used with SF_DISABLE_SYSTEM_FRAMES.
 */

#pragma once

#ifdef SF_DISABLE_SYSTEM_FRAMES
#error "sf_node.h needs system messages (Heartbeat, LinkStats); do not define SF_DISABLE_SYSTEM_FRAMES"
#endif

#include "frame_profiles.h"

/* sf_system.structframe.h, like every generated package header, defines the alias macro
 * get_message_info; keep the one the application's own headers set (or none). This header
 * never uses that name itself. */
#ifdef get_message_info
#if defined(__GNUC__) || defined(__clang__) || defined(_MSC_VER)
#pragma push_macro("get_message_info")
#include "sf_system.structframe.h"
#pragma pop_macro("get_message_info")
#else
#include "sf_system.structframe.h" /* other compilers: include sf_node.h before package headers */
#endif
#else
#include "sf_system.structframe.h"
#undef get_message_info
#endif

#ifdef __cplusplus
extern "C" {
#endif

/* Transmit buffer size inside sf_node_t. The default fits LinkStats, the largest frame the node
 * sends by itself, with the largest profile framing (Network: 9 header + 2 CRC bytes). */
#ifndef SF_NODE_TX_BUF
#define SF_NODE_TX_BUF 64
#endif
#if SF_NODE_TX_BUF < (1 + SF_SYSTEM_LINK_STATS_MAX_SIZE + 11)
#error "SF_NODE_TX_BUF must fit a LinkStats frame (52 bytes)"
#endif

/* Bytes of a transmit buffer that fits any system message with a tail_size-byte tail on every
 * profile (11 bytes of framing at most, the SYS_MSG_ID byte, and 14 fixed bytes, the most of
 * the messages that take a tail). SF_NODE_TX_BUF_FOR_TAIL(SF_SYSTEM_FRAME_MAX_TAIL) fits all. */
#define SF_NODE_TX_BUF_FOR_TAIL(tail_size) ((size_t)(tail_size) + 11u + 1u + 14u)

/* Handlers of other system messages a node can hold (sf_node_register). The link-test
 * responder (sf_link_test.h) uses 3. */
#ifndef SF_NODE_MAX_HANDLERS
#define SF_NODE_MAX_HANDLERS 4
#endif
#if SF_NODE_MAX_HANDLERS < 1
#error "SF_NODE_MAX_HANDLERS must be at least 1"
#endif

/* Timer callbacks a node can hold (sf_node_add_poller). The link-test responder uses 1. */
#ifndef SF_NODE_MAX_POLLERS
#define SF_NODE_MAX_POLLERS 2
#endif
#if SF_NODE_MAX_POLLERS < 1
#error "SF_NODE_MAX_POLLERS must be at least 1"
#endif

/* Signed a - b of two u32 values (times or counters that may have wrapped). */
static inline int32_t sf_u32_diff(uint32_t a, uint32_t b) {
    uint32_t d = a - b;
    if (d <= (uint32_t)INT32_MAX) {
        return (int32_t)d;
    }
    return -(int32_t)~d - 1;  /* d - 2^32, with no out-of-range conversion */
}

/* A package for sf_combine_wire_hashes: its id (0 when it has none), name and WIRE_HASH. */
typedef struct {
    uint8_t package_id;
    const char* name;
    uint32_t wire_hash;
} sf_wire_package_t;

static inline bool sf_wire_package_before(const sf_wire_package_t* a, const sf_wire_package_t* b) {
    if (a->package_id != b->package_id) return a->package_id < b->package_id;
    return strcmp(a->name, b->name) < 0;
}

/* The wire hash of several packages together, for a node whose schema spans them: FNV-1a-32
 * over each package's WIRE_HASH as a little-endian u32, in order of package id and then name;
 * one package's combined hash is its own. The umbrella header's STRUCTFRAME_ALL_WIRE_HASH is
 * this value over every package generated with it. The array is left as it is; list each
 * package once. */
static inline uint32_t sf_combine_wire_hashes(const sf_wire_package_t* packages, size_t count) {
    if (count == 1) return packages[0].wire_hash;
    uint32_t h = 0x811C9DC5u;
    const sf_wire_package_t* prev = NULL;
    for (size_t taken = 0; taken < count; taken++) {
        const sf_wire_package_t* next = NULL; /* the first package after prev */
        for (size_t i = 0; i < count; i++) {
            const sf_wire_package_t* p = &packages[i];
            if (prev && !sf_wire_package_before(prev, p)) continue;
            if (!next || sf_wire_package_before(p, next)) next = p;
        }
        if (!next) break;
        for (unsigned b = 0; b < 4; b++) {
            h ^= (uint8_t)(next->wire_hash >> (8u * b));
            h *= 0x01000193u;
        }
        prev = next;
    }
    return h;
}

/* What the node knows about a node it hears heartbeats from. */
typedef struct sf_peer {
    uint8_t sys_id;
    uint8_t comp_id;
    bool up;
    uint32_t last_ms;          /* when its last heartbeat arrived */
    uint32_t counter;
    uint32_t uptime_ms;
    uint16_t interval_ms;      /* its advertised heartbeat period */
    uint8_t state;
    uint32_t wire_hash;
    uint8_t node_type;
    uint8_t flags;
    uint8_t protocol_version;
    uint32_t lost;             /* heartbeats missed while it was up (wraps) */
    bool has_link_stats;       /* last_link_stats is set */
    SfSystemLinkStats last_link_stats;
} sf_peer_t;

/* Callbacks of a node. Every member may be NULL except write; each receives ctx first. */
typedef struct sf_node_callbacks {
    /* Write one complete frame; return false when the link would block (the frame is then
     * not sent and uses no sequence number). */
    bool (*write)(void* ctx, const uint8_t* data, size_t len);
    /* An application frame completed by sf_node_feed. frame->msg_data is valid only during
     * the call. Not called by sf_node_push_byte, which returns the frame instead. */
    void (*on_frame)(void* ctx, const frame_msg_info_t* frame);
    void (*on_peer_up)(void* ctx, const sf_peer_t* peer);
    void (*on_peer_down)(void* ctx, const sf_peer_t* peer);
    /* The peer's counter or uptime went backwards; peer holds the new values. */
    void (*on_restart)(void* ctx, const sf_peer_t* peer);
    void (*on_state_change)(void* ctx, const sf_peer_t* peer, uint8_t old_state);
    void (*on_schema_mismatch)(void* ctx, const sf_peer_t* peer, uint32_t their_hash);
    void (*on_link_stats)(void* ctx, const sf_peer_t* peer, const SfSystemLinkStats* stats);
    void* ctx;
} sf_node_callbacks_t;

/* Callbacks with every member NULL. */
static inline sf_node_callbacks_t sf_node_callbacks_empty(void) {
    sf_node_callbacks_t cb;
    memset(&cb, 0, sizeof(cb));
    return cb;
}

/* Heartbeat service settings. enabled controls sending only; peers are always tracked. */
typedef struct sf_heartbeat_config {
    bool enabled;              /* default false */
    uint16_t interval_ms;      /* default 1000 */
    uint8_t node_type;         /* default 0 */
    uint32_t stats_every;      /* LinkStats after every Nth heartbeat (0 = off, the default) */
    uint32_t timeout_factor;   /* a peer is down after k x its interval (default 3) */
} sf_heartbeat_config_t;

/* The default heartbeat settings (sending off, 1000 ms, k = 3, no LinkStats). */
static inline sf_heartbeat_config_t sf_heartbeat_config_default(void) {
    sf_heartbeat_config_t hb;
    memset(&hb, 0, sizeof(hb));
    hb.interval_ms = 1000;
    hb.timeout_factor = 3;
    return hb;
}

struct sf_node;

/* Handler of a system message other than Heartbeat and LinkStats. frame->msg_data holds the
 * message's fixed fields (frame->msg_id is its SYS_MSG_ID); tail/tail_size its raw tail. */
typedef void (*sf_node_handler_fn)(void* ctx, struct sf_node* node, const frame_msg_info_t* frame,
                                   const uint8_t* tail, size_t tail_size, uint32_t now_ms);

typedef struct sf_node_handler {
    uint8_t sys_msg_id;
    uint8_t capability;        /* Capability bits added to the heartbeat flags */
    sf_node_handler_fn fn;
    void* ctx;
} sf_node_handler_t;

/* Timer callback of a service, called by every sf_node_poll after the heartbeat. */
typedef void (*sf_node_poller_fn)(void* ctx, struct sf_node* node, uint32_t now_ms);

typedef struct sf_node_poller {
    sf_node_poller_fn fn;
    void* ctx;
} sf_node_poller_t;

/* Reader diagnostics plus the node's own counters (a snapshot). */
typedef struct sf_node_diagnostics {
    frame_parser_diagnostics_t reader;
    uint64_t rx_bytes;
    uint32_t rx_frames;        /* valid frames received, application and system */
    uint64_t tx_bytes;
    uint32_t tx_frames;
    uint32_t peers_dropped;    /* heartbeats from new peers ignored because the table was full */
} sf_node_diagnostics_t;

/* A link endpoint: frame reader, transmit sequence, identity and the heartbeat service.
 * Fields are public for inspection; change only heartbeat and state (or use the setters). */
typedef struct sf_node {
    accumulating_reader_t reader;
    const profile_config_t* config;
    bool (*message_info)(uint16_t msg_id, message_info_t* info);   /* the application's */
    sf_node_callbacks_t cb;
    sf_heartbeat_config_t heartbeat;
    uint8_t sys_id;
    uint8_t comp_id;
    uint32_t wire_hash;
    uint8_t state;             /* a NodeState value, NODE_STATE_BOOT initially */
    bool respond_to_ping;      /* the built-in Ping responder; true initially */

    sf_peer_t* peers;          /* in the order they were first heard */
    size_t peer_count;
    size_t max_peers;

    uint8_t tx_seq;
    uint32_t tx_frames;
    uint64_t tx_bytes;
    uint32_t rx_frames;
    uint64_t rx_bytes;
    uint32_t peers_dropped;

    bool hb_started;
    uint32_t hb_start_ms;
    uint32_t hb_counter;
    uint32_t hb_next;

    sf_node_handler_t handlers[SF_NODE_MAX_HANDLERS];
    size_t handler_count;
    sf_node_poller_t pollers[SF_NODE_MAX_POLLERS];
    size_t poller_count;

    uint8_t* tx_ext;           /* the caller's transmit buffer (sf_node_set_tx_buffer), or NULL */
    size_t tx_ext_size;
    uint8_t tx[SF_NODE_TX_BUF];
} sf_node_t;

/**
 * Initialize a node. message_info is the application's message-info lookup (the generated
 * <package>_get_message_info); rx_buffer is the reader's internal buffer; peers is storage for
 * max_peers peers; callbacks is copied (NULL = none; set write before sending). The heartbeat
 * starts with sf_heartbeat_config_default() (sending off): change node->heartbeat before the
 * first sf_node_poll.
 */
static inline void sf_node_init(sf_node_t* node, const profile_config_t* config,
                                bool (*message_info)(uint16_t msg_id, message_info_t* info),
                                uint8_t* rx_buffer, size_t rx_buffer_size,
                                sf_peer_t* peers, size_t max_peers,
                                const sf_node_callbacks_t* callbacks,
                                uint8_t sys_id, uint8_t comp_id, uint32_t wire_hash) {
    memset(node, 0, sizeof(*node));
    accumulating_reader_init(&node->reader, config, rx_buffer, rx_buffer_size, message_info);
    accumulating_reader_set_deliver_system_frames(&node->reader, true);
    node->config = config;
    node->message_info = message_info;
    node->cb = callbacks ? *callbacks : sf_node_callbacks_empty();
    node->heartbeat = sf_heartbeat_config_default();
    node->sys_id = sys_id;
    node->comp_id = comp_id;
    node->wire_hash = wire_hash;
    node->state = (uint8_t)NODE_STATE_BOOT;
    node->respond_to_ping = true;
    node->peers = peers;
    node->max_peers = peers ? max_peers : 0;
}

/* Set the state field of the node's heartbeats (a NodeState value). */
static inline void sf_node_set_state(sf_node_t* node, uint8_t state) { node->state = state; }

/* Capability bits of this node's heartbeat (set by the services it runs). */
static inline uint8_t sf_node_capabilities(const sf_node_t* node) {
    uint8_t caps = 0;
    size_t i;
    if (node->heartbeat.stats_every > 0) caps |= (uint8_t)CAPABILITY_LINK_STATS;
    for (i = 0; i < node->handler_count; i++) caps |= node->handlers[i].capability;
    return caps;
}

/* True when a message for (target_sys, target_comp) is for this node; 0 is a wildcard. */
static inline bool sf_node_addressed_to_me(const sf_node_t* node, uint8_t target_sys, uint8_t target_comp) {
    return (target_sys == 0 || target_sys == node->sys_id) &&
           (target_comp == 0 || target_comp == node->comp_id);
}

/* Route system message sys_msg_id to fn (replacing an earlier handler of the same id);
 * capability is added to the heartbeat flags. False when SF_NODE_MAX_HANDLERS are in use. */
static inline bool sf_node_register(sf_node_t* node, uint8_t sys_msg_id, sf_node_handler_fn fn,
                                    void* ctx, uint8_t capability) {
    size_t i;
    for (i = 0; i < node->handler_count; i++) {
        if (node->handlers[i].sys_msg_id == sys_msg_id) break;
    }
    if (i == node->handler_count) {
        if (node->handler_count >= SF_NODE_MAX_HANDLERS) return false;
        node->handler_count++;
    }
    node->handlers[i].sys_msg_id = sys_msg_id;
    node->handlers[i].capability = capability;
    node->handlers[i].fn = fn;
    node->handlers[i].ctx = ctx;
    return true;
}

/* Call fn(ctx, node, now_ms) from every sf_node_poll, after the heartbeat (in the order the
 * pollers were added). False when SF_NODE_MAX_POLLERS are in use. */
static inline bool sf_node_add_poller(sf_node_t* node, sf_node_poller_fn fn, void* ctx) {
    if (fn == NULL || node->poller_count >= SF_NODE_MAX_POLLERS) return false;
    node->pollers[node->poller_count].fn = fn;
    node->pollers[node->poller_count].ctx = ctx;
    node->poller_count++;
    return true;
}

/* Encode the node's frames into buffer (size bytes, the caller's storage, which must outlive
 * the node's use of it) instead of the embedded SF_NODE_TX_BUF bytes; NULL goes back to the
 * embedded buffer. False (nothing changed) when size is smaller than SF_NODE_TX_BUF. */
static inline bool sf_node_set_tx_buffer(sf_node_t* node, uint8_t* buffer, size_t size) {
    if (buffer != NULL && size < SF_NODE_TX_BUF) return false;
    node->tx_ext = buffer;
    node->tx_ext_size = buffer ? size : 0;
    return true;
}

/* The node's transmit buffer and its size. A service may place a system message's tail in it
 * at profile_header_size(config) + 1 + the message's fixed size before sf_node_send_system. */
static inline uint8_t* sf_node_tx_buffer(sf_node_t* node, size_t* size) {
    if (node->tx_ext != NULL) {
        *size = node->tx_ext_size;
        return node->tx_ext;
    }
    *size = sizeof(node->tx);
    return node->tx;
}

/* Largest tail of system message sys_msg_id the node can send: the profile's tail limit
 * (profile_system_tail_limit), or less when the node's transmit buffer holds less. */
static inline size_t sf_node_tail_capacity(sf_node_t* node, uint8_t sys_msg_id) {
    message_info_t info;
    size_t size, overhead;
    size_t limit = profile_system_tail_limit(node->config, sys_msg_id);
    (void)sf_node_tx_buffer(node, &size);
    if (limit == 0 || !sf_system_frame_message_info(sys_msg_id, &info)) return 0;
    overhead = (size_t)profile_overhead(node->config) + 1 + info.min_size;
    if (size <= overhead) return 0;
    return size - overhead < limit ? size - overhead : limit;
}

/* The peer heard as (sys_id, comp_id), or NULL. */
static inline sf_peer_t* sf_node_find_peer(sf_node_t* node, uint8_t sys_id, uint8_t comp_id) {
    size_t i;
    for (i = 0; i < node->peer_count; i++) {
        if (node->peers[i].sys_id == sys_id && node->peers[i].comp_id == comp_id) return &node->peers[i];
    }
    return NULL;
}

/* The node's link counters as a LinkStats message. */
static inline SfSystemLinkStats sf_node_link_stats(const sf_node_t* node) {
    SfSystemLinkStats s;
    SfSystemLinkStats_init(&s);
    s.rx_bytes = node->rx_bytes;
    s.tx_bytes = node->tx_bytes;
    s.rx_frames = node->rx_frames;
    s.tx_frames = node->tx_frames;
    s.crc_failures = node->reader.diagnostics.cnt_crc_failures;
    s.sync_recoveries = node->reader.diagnostics.cnt_sync_recoveries;
    s.seq_gaps = node->reader.diagnostics.cnt_seq_gaps;
    s.len_errors = node->reader.diagnostics.cnt_len_errors;
    return s;
}

/* Reader diagnostics plus rx/tx and dropped-peer counters. */
static inline sf_node_diagnostics_t sf_node_diagnostics(const sf_node_t* node) {
    sf_node_diagnostics_t d;
    d.reader = node->reader.diagnostics;
    d.rx_bytes = node->rx_bytes;
    d.rx_frames = node->rx_frames;
    d.tx_bytes = node->tx_bytes;
    d.tx_frames = node->tx_frames;
    d.peers_dropped = node->peers_dropped;
    return d;
}

/*---------------------------------------------------------------------------
 * Transmit
 *-------------------------------------------------------------------------*/

/* Write an encoded frame; the sequence advances and tx counters count only when it went out. */
static inline bool _sf_node_emit(sf_node_t* node, const uint8_t* frame, size_t len) {
    if (len == 0 || node->cb.write == NULL || !node->cb.write(node->cb.ctx, frame, len)) return false;
    node->tx_seq = (uint8_t)(node->tx_seq + 1);
    node->tx_frames++;
    node->tx_bytes += len;
    return true;
}

/**
 * Send an application message encoded into buffer (buffer_size bytes, caller scratch space):
 * msg_id as in the generated <NAME>_MSG_ID (package in the high byte), base_size and magic
 * bytes as in the generated message info. The payload may already sit in buffer at
 * buffer + profile_header_size(config). It shares the transmit sequence with system messages.
 * Returns false (and uses no sequence number) when write would block or the frame does not
 * fit buffer.
 */
static inline bool sf_node_send_ext(sf_node_t* node, uint8_t* buffer, size_t buffer_size,
                                    uint16_t msg_id, const uint8_t* payload, size_t payload_size,
                                    size_t base_size, uint8_t magic1, uint8_t magic2) {
    size_t len = profile_encode_message(node->config, buffer, buffer_size, node->tx_seq,
                                        node->sys_id, node->comp_id, (uint8_t)((msg_id >> 8) & 0xFF),
                                        msg_id, payload, payload_size, base_size, magic1, magic2);
    return _sf_node_emit(node, buffer, len);
}

/* Send an application message through the node's SF_NODE_TX_BUF buffer, with the base size
 * and magic bytes from the message-info function the node was given. False when msg_id is unknown,
 * the frame does not fit, or write would block. */
static inline bool sf_node_send(sf_node_t* node, uint16_t msg_id, const uint8_t* payload, size_t payload_size) {
    message_info_t info;
    if (node->message_info == NULL || !node->message_info(msg_id, &info)) return false;
    size_t size;
    uint8_t* buffer = sf_node_tx_buffer(node, &size);
    return sf_node_send_ext(node, buffer, size, msg_id, payload, payload_size,
                            info.base_size < payload_size ? info.base_size : payload_size,
                            info.magic1, info.magic2);
}

/* Send system message sys_msg_id (its serialized fixed fields and an optional raw tail) as an
 * id-0 frame encoded into buffer (see profile_encode_system_frame). False when the message
 * cannot be encoded into buffer or write would block. */
static inline bool sf_node_send_system_ext(sf_node_t* node, uint8_t* buffer, size_t buffer_size,
                                           uint8_t sys_msg_id, const uint8_t* fixed, size_t fixed_size,
                                           const uint8_t* tail, size_t tail_size) {
    size_t len = profile_encode_system_frame(node->config, buffer, buffer_size, node->tx_seq,
                                             node->sys_id, node->comp_id, sys_msg_id, fixed,
                                             fixed_size, tail, tail_size);
    return _sf_node_emit(node, buffer, len);
}

/* sf_node_send_system_ext through the node's transmit buffer (sf_node_tx_buffer). */
static inline bool sf_node_send_system(sf_node_t* node, uint8_t sys_msg_id, const uint8_t* fixed,
                                       size_t fixed_size, const uint8_t* tail, size_t tail_size) {
    size_t size;
    uint8_t* buffer = sf_node_tx_buffer(node, &size);
    return sf_node_send_system_ext(node, buffer, size, sys_msg_id, fixed, fixed_size, tail, tail_size);
}

/* Send a Heartbeat message as given (sf_node_poll sends the node's own). */
static inline bool sf_node_send_heartbeat_msg(sf_node_t* node, const SfSystemHeartbeat* hb) {
    uint8_t fixed[SF_SYSTEM_HEARTBEAT_MAX_SIZE];
    size_t n = SfSystemHeartbeat_serialize(hb, fixed);
    return sf_node_send_system(node, SF_SYSTEM_HEARTBEAT_MSG_ID, fixed, n, NULL, 0);
}

/* Send a LinkStats message as given (sf_node_poll sends the node's own every stats_every). */
static inline bool sf_node_send_link_stats_msg(sf_node_t* node, const SfSystemLinkStats* stats) {
    uint8_t fixed[SF_SYSTEM_LINK_STATS_MAX_SIZE];
    size_t n = SfSystemLinkStats_serialize(stats, fixed);
    return sf_node_send_system(node, SF_SYSTEM_LINK_STATS_MSG_ID, fixed, n, NULL, 0);
}

/*---------------------------------------------------------------------------
 * Receive
 *-------------------------------------------------------------------------*/

static inline bool _sf_node_mismatch(const sf_node_t* node, uint32_t their_hash) {
    return node->wire_hash != 0 && their_hash != 0 && their_hash != node->wire_hash;
}

static inline void _sf_node_record(sf_peer_t* peer, const SfSystemHeartbeat* hb, uint32_t now_ms) {
    peer->last_ms = now_ms;
    peer->counter = hb->counter;
    peer->uptime_ms = hb->uptime_ms;
    peer->interval_ms = hb->interval_ms;
    peer->state = hb->state;
    peer->wire_hash = hb->wire_hash;
    peer->node_type = hb->node_type;
    peer->flags = hb->flags;
    peer->protocol_version = hb->protocol_version;
}

static inline void _sf_node_on_heartbeat(sf_node_t* node, uint8_t sys_id, uint8_t comp_id,
                                         const SfSystemHeartbeat* hb, uint32_t now_ms) {
    const sf_node_callbacks_t* cb = &node->cb;
    sf_peer_t* peer = sf_node_find_peer(node, sys_id, comp_id);
    if (peer == NULL) {
        if (node->peer_count >= node->max_peers) {
            node->peers_dropped++;
            return;
        }
        peer = &node->peers[node->peer_count++];
        memset(peer, 0, sizeof(*peer));
        peer->sys_id = sys_id;
        peer->comp_id = comp_id;
        _sf_node_record(peer, hb, now_ms);
        peer->up = true;
        if (cb->on_peer_up) cb->on_peer_up(cb->ctx, peer);
        if (_sf_node_mismatch(node, hb->wire_hash) && cb->on_schema_mismatch) {
            cb->on_schema_mismatch(cb->ctx, peer, hb->wire_hash);
        }
        return;
    }
    int32_t dc = sf_u32_diff(hb->counter, peer->counter);
    bool restart = dc < 0 || sf_u32_diff(hb->uptime_ms, peer->uptime_ms) < 0;
    if (!restart && peer->up && dc > 1) peer->lost += (uint32_t)(dc - 1);
    uint8_t old_state = peer->state;
    uint32_t old_hash = peer->wire_hash;
    _sf_node_record(peer, hb, now_ms);
    if (restart && cb->on_restart) cb->on_restart(cb->ctx, peer);
    if (peer->state != old_state && cb->on_state_change) cb->on_state_change(cb->ctx, peer, old_state);
    if (hb->wire_hash != old_hash && _sf_node_mismatch(node, hb->wire_hash) && cb->on_schema_mismatch) {
        cb->on_schema_mismatch(cb->ctx, peer, hb->wire_hash);
    }
    if (!peer->up) {
        peer->up = true;
        if (cb->on_peer_up) cb->on_peer_up(cb->ctx, peer);
    }
}

/* The built-in Ping responder: a Ping for this node is answered with a Pong echoing its time,
 * sequence and padding (an empty tail when the padding does not fit), max_tail set to
 * sf_node_tail_capacity(Pong). */
static inline void _sf_node_answer_ping(sf_node_t* node, const frame_msg_info_t* frame) {
    SfSystemPing ping;
    SfSystemPong pong;
    uint8_t fixed[SF_SYSTEM_PONG_MAX_SIZE];
    size_t tail_size, limit, n;
    const uint8_t* tail = sf_system_frame_tail(frame, &tail_size);
    SfSystemPing_deserialize(frame->msg_data, frame->msg_len, &ping);
    if (!sf_node_addressed_to_me(node, ping.target_sys, ping.target_comp)) return;
    limit = sf_node_tail_capacity(node, SF_SYSTEM_PONG_MSG_ID);
    SfSystemPong_init(&pong);
    pong.t_send_us = ping.t_send_us;
    pong.seq = ping.seq;
    pong.max_tail = (uint16_t)limit;
    n = SfSystemPong_serialize(&pong, fixed);
    if (tail_size > limit) tail_size = 0;
    sf_node_send_system(node, SF_SYSTEM_PONG_MSG_ID, fixed, n, tail_size ? tail : NULL, tail_size);
}

static inline void _sf_node_on_system(sf_node_t* node, const frame_msg_info_t* frame, uint32_t now_ms) {
    size_t i;
    if (frame->msg_id == SF_SYSTEM_HEARTBEAT_MSG_ID) {
        SfSystemHeartbeat hb;
        SfSystemHeartbeat_deserialize(frame->msg_data, frame->msg_len, &hb);
        _sf_node_on_heartbeat(node, frame->system_id, frame->component_id, &hb, now_ms);
    } else if (frame->msg_id == SF_SYSTEM_LINK_STATS_MSG_ID) {
        sf_peer_t* peer = sf_node_find_peer(node, frame->system_id, frame->component_id);
        if (peer != NULL) {
            SfSystemLinkStats_deserialize(frame->msg_data, frame->msg_len, &peer->last_link_stats);
            peer->has_link_stats = true;
            if (node->cb.on_link_stats) node->cb.on_link_stats(node->cb.ctx, peer, &peer->last_link_stats);
        }
    } else {
        for (i = 0; i < node->handler_count; i++) {
            if (node->handlers[i].sys_msg_id == frame->msg_id) {
                size_t tail_size;
                const uint8_t* tail = sf_system_frame_tail(frame, &tail_size);
                if (node->handlers[i].fn) {
                    node->handlers[i].fn(node->handlers[i].ctx, node, frame, tail, tail_size, now_ms);
                }
                return;
            }
        }
        if (frame->msg_id == SF_SYSTEM_PING_MSG_ID && node->respond_to_ping) _sf_node_answer_ping(node, frame);
    }
}

/* Count and dispatch a frame from the reader; true when it is an application frame. */
static inline bool _sf_node_accept(sf_node_t* node, const frame_msg_info_t* frame, uint32_t now_ms) {
    if (!frame->valid) return false;
    node->rx_frames++;
    if (frame->is_system) {
        _sf_node_on_system(node, frame, now_ms);
        return false;
    }
    return true;
}

/**
 * Process received bytes (buffer mode): system messages go to the node's services and every
 * completed application frame to callbacks.on_frame. data need not outlive the call (a
 * trailing partial frame is kept in the reader's buffer). Returns the number of application
 * frames. Use either sf_node_feed or sf_node_push_byte on a node, not both.
 */
static inline size_t sf_node_feed(sf_node_t* node, const uint8_t* data, size_t len, uint32_t now_ms) {
    frame_msg_info_t frame = frame_msg_info_empty();
    size_t apps = 0;
    node->rx_bytes += len;
    accumulating_reader_add_data(&node->reader, data, len);
    while (accumulating_reader_try_next(&node->reader, &frame)) {
        if (_sf_node_accept(node, &frame, now_ms)) {
            apps++;
            if (node->cb.on_frame) node->cb.on_frame(node->cb.ctx, &frame);
        }
    }
    /* The reader keeps no pointer into data past this call. */
    node->reader.current_buffer = NULL;
    node->reader.current_size = 0;
    node->reader.current_offset = 0;
    return apps;
}

/**
 * Process one received byte (stream mode, e.g. from a UART interrupt): system messages go to
 * the node's services; a completed application frame is returned (valid), otherwise an
 * invalid result. callbacks.on_frame is not called. Use either sf_node_feed or
 * sf_node_push_byte on a node, not both.
 */
static inline frame_msg_info_t sf_node_push_byte(sf_node_t* node, uint8_t byte, uint32_t now_ms) {
    frame_msg_info_t frame = accumulating_reader_push_byte(&node->reader, byte);
    node->rx_bytes += 1;
    if (_sf_node_accept(node, &frame, now_ms)) return frame;
    if (frame.valid) {
        frame.valid = false;   /* a system message, already handled */
    }
    return frame;
}

/*---------------------------------------------------------------------------
 * Timers
 *-------------------------------------------------------------------------*/

static inline void _sf_node_send_heartbeat(sf_node_t* node, uint32_t now_ms) {
    const sf_heartbeat_config_t* cfg = &node->heartbeat;
    uint32_t counter = node->hb_counter;
    SfSystemHeartbeat hb;
    node->hb_counter = counter + 1u;   /* a skipped heartbeat still uses its number */
    SfSystemHeartbeat_init(&hb);
    hb.uptime_ms = now_ms - node->hb_start_ms;
    hb.counter = counter;
    hb.wire_hash = node->wire_hash;
    hb.interval_ms = cfg->interval_ms;
    hb.protocol_version = SF_SYSTEM_PROTOCOL_VERSION;
    hb.node_type = cfg->node_type;
    hb.state = node->state;
    hb.flags = sf_node_capabilities(node);
    sf_node_send_heartbeat_msg(node, &hb);
    if (cfg->stats_every > 0 && counter % cfg->stats_every == 0) {
        SfSystemLinkStats stats = sf_node_link_stats(node);
        sf_node_send_link_stats_msg(node, &stats);
    }
}

static inline void _sf_node_poll_heartbeat(sf_node_t* node, uint32_t now_ms) {
    const sf_heartbeat_config_t* cfg = &node->heartbeat;
    if (!cfg->enabled) return;
    if (!node->hb_started) {
        node->hb_started = true;
        node->hb_start_ms = now_ms;
        node->hb_next = now_ms;
    }
    int32_t late = sf_u32_diff(now_ms, node->hb_next);
    if (late < 0) return;
    _sf_node_send_heartbeat(node, now_ms);
    if ((int64_t)late >= (int64_t)cfg->interval_ms) {
        node->hb_next = now_ms + cfg->interval_ms;   /* no burst catch-up */
    } else {
        node->hb_next += cfg->interval_ms;           /* no drift */
    }
}

/* Run the node's timers: peer timeouts (in table order), then the heartbeat, then the
 * services' pollers. */
static inline void sf_node_poll(sf_node_t* node, uint32_t now_ms) {
    int64_t k = (int64_t)node->heartbeat.timeout_factor;
    size_t i;
    for (i = 0; i < node->peer_count; i++) {
        sf_peer_t* peer = &node->peers[i];
        if (peer->up && peer->interval_ms != 0 &&
            (int64_t)sf_u32_diff(now_ms, peer->last_ms) > k * (int64_t)peer->interval_ms) {
            peer->up = false;
            if (node->cb.on_peer_down) node->cb.on_peer_down(node->cb.ctx, peer);
        }
    }
    _sf_node_poll_heartbeat(node, now_ms);
    for (i = 0; i < node->poller_count; i++) {
        node->pollers[i].fn(node->pollers[i].ctx, node, now_ms);
    }
}

#ifdef __cplusplus
}
#endif
