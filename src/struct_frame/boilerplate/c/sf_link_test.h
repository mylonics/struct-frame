/* Link tests (C): the PRBS pattern, the receiving side's counter and the link-test responder. */
/*
 * A link-test session (conformance section 9.7) is started by an initiator (a host-language
 * LinkTestRunner) and served by a responder running on a node. Data frames are LinkTestData
 * messages whose tail is a pseudo-random pattern (sf_prbs) both sides can compute, so the
 * receiving side can tell received, lost, duplicate, reordered and corrupted frames apart
 * exactly (sf_link_test_counter_t, with a 256-number bitmap window).
 *
 * Modes: UPLINK (the initiator sends, the responder counts and answers Stop with a
 * LinkTestReport), DOWNLINK (the responder sends from sf_node_poll, paced at rate_hz) and ECHO
 * (the responder sends each data frame back unchanged). The C runtime has the responder only.
 *
 * Header-only, allocates nothing, reads no clock (the node's milliseconds only; an UPLINK
 * counter stamps frames with now_ms * 1000 microseconds). Storage is the caller's: the
 * sf_link_test_responder_t (about 200 bytes) and the node it serves.
 *
 * Use:
 *   static uint8_t tx_buf[SF_NODE_TX_BUF_FOR_TAIL(256)];
 *   static sf_link_test_responder_t responder;
 *   sf_node_set_tx_buffer(&node, tx_buf, sizeof tx_buf);   (optional, see below)
 *   sf_link_test_responder_init(&responder, &node);
 *   ... sf_node_feed / sf_node_poll as usual.
 *
 * Payload size limit: the responder accepts payload_size up to
 * sf_node_tail_capacity(node, LinkTestData), the smaller of the profile's tail limit and what
 * the node's transmit buffer holds, advertises it as max_tail in its LinkTestAck and answers
 * TOO_LARGE above it (in every mode). With the node's default 64-byte buffer that is 64 - 17 =
 * 47 bytes on the Network profile; give the node a buffer of
 * SF_NODE_TX_BUF_FOR_TAIL(profile_system_tail_limit(config, LinkTestData)) bytes (at most
 * SF_NODE_TX_BUF_FOR_TAIL(SF_SYSTEM_FRAME_MAX_TAIL) = 1050) to accept everything the profile
 * can carry, as the Python reference does. The receive side needs a reader buffer that holds
 * the largest data frame as well.
 *
 * Needs SF_NODE_MAX_HANDLERS >= 3 free handler slots (Start, Data, Stop) and one poller slot.
 */

#pragma once

#include "sf_node.h"

#ifdef __cplusplus
extern "C" {
#endif

#define SF_LINK_TEST_WINDOW 256          /* sequence numbers remembered below the highest one */
#define SF_LINK_TEST_MAX_BURST 32        /* data frames a sender writes per poll at most */
#define SF_LINK_TEST_IDLE_GRACE_MS 2000  /* a responder ends a session after duration_ms + this without data */

/*---------------------------------------------------------------------------
 * PRBS
 *-------------------------------------------------------------------------*/

static inline uint32_t sf_splitmix32(uint32_t x) {
    x += 0x9E3779B9u;
    x ^= x >> 16;
    x *= 0x85EBCA6Bu;
    x ^= x >> 13;
    x *= 0xC2B2AE35u;
    x ^= x >> 16;
    return x;
}

/* The xorshift32 state data frame seq starts from (never zero). */
static inline uint32_t _sf_prbs_state(uint32_t seed, uint32_t test_id, uint32_t seq) {
    uint32_t x = sf_splitmix32(sf_splitmix32(seed ^ test_id) ^ seq);
    return x ? x : 0x9E3779B9u;
}

static inline uint8_t _sf_prbs_next(uint32_t* x) {
    uint32_t v = *x;
    v ^= v << 13;
    v ^= v >> 17;
    v ^= v << 5;
    *x = v;
    return (uint8_t)(v & 0xFFu);
}

/* Write the n-byte pattern of data frame seq of session (seed, test_id) to out. */
static inline void sf_prbs(uint32_t seed, uint32_t test_id, uint32_t seq, uint8_t* out, size_t n) {
    uint32_t x = _sf_prbs_state(seed, test_id, seq);
    size_t i;
    for (i = 0; i < n; i++) out[i] = _sf_prbs_next(&x);
}

/* True when data (len bytes) is exactly the n-byte pattern of data frame seq. */
static inline bool sf_prbs_matches(uint32_t seed, uint32_t test_id, uint32_t seq, const uint8_t* data,
                                   size_t len, size_t n) {
    uint32_t x = _sf_prbs_state(seed, test_id, seq);
    size_t i;
    if (len != n) return false;
    for (i = 0; i < n; i++) {
        if (data[i] != _sf_prbs_next(&x)) return false;
    }
    return true;
}

/*---------------------------------------------------------------------------
 * Counting (conformance 9.7, identical in every runtime)
 *-------------------------------------------------------------------------*/

/* The receiving side's counters. Bit i of window is sequence number highest - i. */
typedef struct sf_link_test_counter {
    uint32_t seed;
    uint8_t test_id;
    uint16_t payload_size;
    uint32_t frame_count;
    uint32_t crc_start;        /* reader diagnostics at Start */
    uint32_t sync_start;
    int64_t highest;           /* -1 before the first frame */
    uint32_t window[SF_LINK_TEST_WINDOW / 32];
    int64_t missing;
    uint32_t received;
    uint32_t corrupted;
    uint32_t duplicate;
    uint32_t reordered;
    uint64_t bytes_received;
    bool has_first;
    uint64_t first_us;
    uint64_t last_us;
} sf_link_test_counter_t;

static inline void sf_link_test_counter_init(sf_link_test_counter_t* c, uint32_t seed, uint8_t test_id,
                                             uint16_t payload_size, uint32_t frame_count,
                                             uint32_t crc_start, uint32_t sync_start) {
    memset(c, 0, sizeof(*c));
    c->seed = seed;
    c->test_id = test_id;
    c->payload_size = payload_size;
    c->frame_count = frame_count;
    c->crc_start = crc_start;
    c->sync_start = sync_start;
    c->highest = -1;
}

/* Move every remembered number n places further from highest (older); n >= 256 clears. */
static inline void _sf_link_test_window_shift(uint32_t* w, uint64_t n) {
    const int words = SF_LINK_TEST_WINDOW / 32;
    int k, by_words, by_bits;
    if (n >= SF_LINK_TEST_WINDOW) {
        memset(w, 0, sizeof(uint32_t) * (size_t)words);
        return;
    }
    by_words = (int)(n / 32);
    by_bits = (int)(n % 32);
    for (k = words - 1; k >= 0; k--) {
        uint32_t v = 0;
        if (k >= by_words) {
            v = w[k - by_words] << by_bits;
            if (by_bits != 0 && k > by_words) v |= w[k - by_words - 1] >> (32 - by_bits);
        }
        w[k] = v;
    }
}

/* Count one data frame of the session: seq, its tail, the frame's wire length and the time it
 * arrived (microseconds). */
static inline void sf_link_test_counter_add(sf_link_test_counter_t* c, uint32_t seq, const uint8_t* tail,
                                            size_t tail_size, size_t wire_len, uint64_t now_us) {
    int64_t s = (int64_t)seq;
    if (!sf_prbs_matches(c->seed, c->test_id, seq, tail, tail_size, c->payload_size)) {
        c->corrupted++;
        return;
    }
    if (s > c->highest) {
        c->missing += s - c->highest - 1;
        _sf_link_test_window_shift(c->window, (uint64_t)(s - c->highest));
        c->window[0] |= 1u;
        c->highest = s;
    } else if (s > c->highest - SF_LINK_TEST_WINDOW) {
        uint32_t i = (uint32_t)(c->highest - s);
        uint32_t bit = 1u << (i % 32);
        if (c->window[i / 32] & bit) {
            c->duplicate++;
            return;
        }
        c->reordered++;
        c->missing--;
        c->window[i / 32] |= bit;
    } else {
        c->duplicate++;   /* older than the window: cannot be told apart */
        return;
    }
    c->received++;
    c->bytes_received += (uint64_t)wire_len;
    if (!c->has_first) {
        c->has_first = true;
        c->first_us = now_us;
    }
    c->last_us = now_us;
}

/* Frames lost: the gaps, plus the frames after the highest one when frame_count was set. */
static inline uint32_t sf_link_test_counter_lost(const sf_link_test_counter_t* c) {
    int64_t lost = c->missing;
    if (c->frame_count != 0 && c->highest + 1 < (int64_t)c->frame_count) {
        lost += (int64_t)c->frame_count - (c->highest + 1);
    }
    return (uint32_t)(uint64_t)lost;
}

/* The counters as a LinkTestReport; crc_now/sync_now are the reader diagnostics now. */
static inline SfSystemLinkTestReport sf_link_test_counter_report(const sf_link_test_counter_t* c,
                                                                 uint32_t crc_now, uint32_t sync_now) {
    SfSystemLinkTestReport r;
    SfSystemLinkTestReport_init(&r);
    r.bytes_received = c->bytes_received;
    r.frames_received = c->received;
    r.frames_corrupted = c->corrupted;
    r.frames_lost = sf_link_test_counter_lost(c);
    r.frames_duplicate = c->duplicate;
    r.frames_reordered = c->reordered;
    r.first_to_last_us = c->has_first ? (uint32_t)(c->last_us - c->first_us) : 0u;
    r.crc_failures = crc_now - c->crc_start;
    r.sync_recoveries = sync_now - c->sync_start;
    r.test_id = c->test_id;
    return r;
}

/*---------------------------------------------------------------------------
 * Sending
 *-------------------------------------------------------------------------*/

/* Sends a session's data frames from poll: paced at rate_hz (0 = as fast as the link accepts,
 * at most SF_LINK_TEST_MAX_BURST per poll), until frame_count frames or duration_ms (0 =
 * unlimited). A refused frame is retried on the next poll, never skipped. */
typedef struct sf_link_test_sender {
    SfSystemLinkTestStart start;
    uint32_t start_ms;
    uint32_t next_seq;
    bool done;
} sf_link_test_sender_t;

static inline void sf_link_test_sender_init(sf_link_test_sender_t* s, const SfSystemLinkTestStart* start,
                                            uint32_t start_ms) {
    memset(s, 0, sizeof(*s));
    s->start = *start;
    s->start_ms = start_ms;
}

/* Send what is due at now_ms; returns the number of frames sent. The pattern is written
 * straight into the node's transmit buffer (it must fit the frame; see the file comment). */
static inline uint32_t sf_link_test_sender_poll(sf_link_test_sender_t* s, sf_node_t* node, uint32_t now_ms) {
    const SfSystemLinkTestStart* st = &s->start;
    uint32_t sent = 0;
    while (!s->done && sent < SF_LINK_TEST_MAX_BURST) {
        SfSystemLinkTestData data;
        uint8_t fixed[SF_SYSTEM_LINK_TEST_DATA_MAX_SIZE];
        size_t size, n, offset;
        uint8_t* buffer;
        if (st->frame_count != 0 && s->next_seq >= st->frame_count) {
            s->done = true;
            break;
        }
        if (st->duration_ms != 0 && (int64_t)sf_u32_diff(now_ms, s->start_ms) >= (int64_t)st->duration_ms) {
            s->done = true;
            break;
        }
        if (st->rate_hz != 0) {
            uint32_t due = (uint32_t)((uint64_t)s->start_ms + (uint64_t)s->next_seq * 1000u / st->rate_hz);
            if (sf_u32_diff(now_ms, due) < 0) break;
        }
        SfSystemLinkTestData_init(&data);
        data.seq = s->next_seq;
        data.test_id = st->test_id;
        n = SfSystemLinkTestData_serialize(&data, fixed);
        buffer = sf_node_tx_buffer(node, &size);
        offset = (size_t)profile_header_size(node->config) + 1 + n;
        if (offset + st->payload_size > size) break;   /* cannot happen after the Start check */
        sf_prbs(st->seed, st->test_id, s->next_seq, buffer + offset, st->payload_size);
        if (!sf_node_send_system(node, SF_SYSTEM_LINK_TEST_DATA_MSG_ID, fixed, n,
                                 st->payload_size ? buffer + offset : NULL, st->payload_size)) {
            break;
        }
        s->next_seq++;
        sent++;
    }
    return sent;
}

/*---------------------------------------------------------------------------
 * Responder
 *-------------------------------------------------------------------------*/

/* Serves link-test sessions on a node, one at a time. Fields are public for inspection. */
typedef struct sf_link_test_responder {
    sf_node_t* node;
    bool active;                       /* a session is running */
    uint8_t peer_sys;                  /* the session's initiator */
    uint8_t peer_comp;
    SfSystemLinkTestStart start;
    uint32_t last_ms;                  /* last data frame (or Start, or frame sent) */
    sf_link_test_counter_t counter;    /* UPLINK */
    sf_link_test_sender_t sender;      /* DOWNLINK */
    bool has_last_report;              /* resent when a Stop is repeated */
    SfSystemLinkTestReport last_report;
} sf_link_test_responder_t;

static inline void _sf_link_test_send_report(sf_node_t* node, const SfSystemLinkTestReport* r) {
    uint8_t fixed[SF_SYSTEM_LINK_TEST_REPORT_MAX_SIZE];
    size_t n = SfSystemLinkTestReport_serialize(r, fixed);
    sf_node_send_system(node, SF_SYSTEM_LINK_TEST_REPORT_MSG_ID, fixed, n, NULL, 0);
}

static inline void _sf_link_test_ack(sf_node_t* node, uint8_t test_id, uint8_t status) {
    SfSystemLinkTestAck ack;
    uint8_t fixed[SF_SYSTEM_LINK_TEST_ACK_MAX_SIZE];
    size_t n;
    SfSystemLinkTestAck_init(&ack);
    ack.max_tail = (uint16_t)sf_node_tail_capacity(node, SF_SYSTEM_LINK_TEST_DATA_MSG_ID);
    ack.test_id = test_id;
    ack.status = status;
    n = SfSystemLinkTestAck_serialize(&ack, fixed);
    sf_node_send_system(node, SF_SYSTEM_LINK_TEST_ACK_MSG_ID, fixed, n, NULL, 0);
}

static inline bool _sf_link_test_from_peer(const sf_link_test_responder_t* r, const frame_msg_info_t* frame) {
    return frame->system_id == r->peer_sys && frame->component_id == r->peer_comp;
}

static inline void _sf_link_test_on_start(void* ctx, sf_node_t* node, const frame_msg_info_t* frame,
                                          const uint8_t* tail, size_t tail_size, uint32_t now_ms) {
    sf_link_test_responder_t* r = (sf_link_test_responder_t*)ctx;
    SfSystemLinkTestStart start;
    uint8_t status;
    (void)tail;
    (void)tail_size;
    SfSystemLinkTestStart_deserialize(frame->msg_data, frame->msg_len, &start);
    if (!sf_node_addressed_to_me(node, start.target_sys, start.target_comp)) return;
    if (r->active) {
        uint8_t a[SF_SYSTEM_LINK_TEST_START_MAX_SIZE], b[SF_SYSTEM_LINK_TEST_START_MAX_SIZE];
        size_t na = SfSystemLinkTestStart_serialize(&r->start, a);
        size_t nb = SfSystemLinkTestStart_serialize(&start, b);
        bool same = _sf_link_test_from_peer(r, frame) && na == nb && memcmp(a, b, na) == 0;
        _sf_link_test_ack(node, start.test_id,
                          (uint8_t)(same ? LINK_TEST_STATUS_OK : LINK_TEST_STATUS_BUSY));
        return;
    }
    if (start.mode != LINK_TEST_MODE_UPLINK && start.mode != LINK_TEST_MODE_DOWNLINK &&
        start.mode != LINK_TEST_MODE_ECHO) {
        status = (uint8_t)LINK_TEST_STATUS_UNSUPPORTED;
    } else if (start.payload_size > sf_node_tail_capacity(node, SF_SYSTEM_LINK_TEST_DATA_MSG_ID)) {
        status = (uint8_t)LINK_TEST_STATUS_TOO_LARGE;
    } else {
        status = (uint8_t)LINK_TEST_STATUS_OK;
        r->active = true;
        r->peer_sys = frame->system_id;
        r->peer_comp = frame->component_id;
        r->start = start;
        r->last_ms = now_ms;
        if (start.mode == LINK_TEST_MODE_UPLINK) {
            sf_link_test_counter_init(&r->counter, start.seed, start.test_id, start.payload_size,
                                      start.frame_count, node->reader.diagnostics.cnt_crc_failures,
                                      node->reader.diagnostics.cnt_sync_recoveries);
        }
        if (start.mode == LINK_TEST_MODE_DOWNLINK) sf_link_test_sender_init(&r->sender, &start, now_ms);
        r->has_last_report = false;
    }
    _sf_link_test_ack(node, start.test_id, status);
}

static inline void _sf_link_test_on_data(void* ctx, sf_node_t* node, const frame_msg_info_t* frame,
                                         const uint8_t* tail, size_t tail_size, uint32_t now_ms) {
    sf_link_test_responder_t* r = (sf_link_test_responder_t*)ctx;
    SfSystemLinkTestData data;
    SfSystemLinkTestData_deserialize(frame->msg_data, frame->msg_len, &data);
    if (!r->active || data.test_id != r->start.test_id || !_sf_link_test_from_peer(r, frame)) return;
    r->last_ms = now_ms;
    if (r->start.mode == LINK_TEST_MODE_UPLINK) {
        sf_link_test_counter_add(&r->counter, data.seq, tail, tail_size, frame->frame_size,
                                 (uint64_t)now_ms * 1000u);
    } else if (r->start.mode == LINK_TEST_MODE_ECHO) {
        /* Sent back unchanged; a refused echo is dropped. */
        uint8_t fixed[SF_SYSTEM_LINK_TEST_DATA_MAX_SIZE];
        size_t n = SfSystemLinkTestData_serialize(&data, fixed);
        sf_node_send_system(node, SF_SYSTEM_LINK_TEST_DATA_MSG_ID, fixed, n, tail, tail_size);
    }
}

static inline void _sf_link_test_on_stop(void* ctx, sf_node_t* node, const frame_msg_info_t* frame,
                                         const uint8_t* tail, size_t tail_size, uint32_t now_ms) {
    sf_link_test_responder_t* r = (sf_link_test_responder_t*)ctx;
    SfSystemLinkTestStop stop;
    (void)tail;
    (void)tail_size;
    (void)now_ms;
    SfSystemLinkTestStop_deserialize(frame->msg_data, frame->msg_len, &stop);
    if (!r->active) {
        if (r->has_last_report && r->last_report.test_id == stop.test_id) {
            _sf_link_test_send_report(node, &r->last_report);
        }
        return;
    }
    if (stop.test_id != r->start.test_id || !_sf_link_test_from_peer(r, frame)) return;
    if (r->start.mode == LINK_TEST_MODE_UPLINK) {
        r->last_report = sf_link_test_counter_report(&r->counter, node->reader.diagnostics.cnt_crc_failures,
                                                     node->reader.diagnostics.cnt_sync_recoveries);
        r->has_last_report = true;
        _sf_link_test_send_report(node, &r->last_report);
    }
    r->active = false;
}

static inline void _sf_link_test_poll(void* ctx, sf_node_t* node, uint32_t now_ms) {
    sf_link_test_responder_t* r = (sf_link_test_responder_t*)ctx;
    if (!r->active) return;
    if (r->start.mode == LINK_TEST_MODE_DOWNLINK && !r->sender.done) {
        if (sf_link_test_sender_poll(&r->sender, node, now_ms) != 0) r->last_ms = now_ms;
    } else if ((int64_t)sf_u32_diff(now_ms, r->last_ms) >
               (int64_t)r->start.duration_ms + SF_LINK_TEST_IDLE_GRACE_MS) {
        r->active = false;   /* the initiator went away */
    }
}

/* Serve link tests on node with r (the caller's storage, which must outlive the node's use of
 * it): registers the LinkTestStart, LinkTestData and LinkTestStop handlers (setting
 * Capability.LINK_TEST in the node's heartbeats) and a poller. Call once per node. False
 * (nothing registered) when the node has too few free handler or poller slots. */
static inline bool sf_link_test_responder_init(sf_link_test_responder_t* r, sf_node_t* node) {
    static const uint8_t ids[3] = {SF_SYSTEM_LINK_TEST_START_MSG_ID, SF_SYSTEM_LINK_TEST_DATA_MSG_ID,
                                   SF_SYSTEM_LINK_TEST_STOP_MSG_ID};
    const uint8_t cap = (uint8_t)CAPABILITY_LINK_TEST;
    size_t i, j, needed = 0;
    for (i = 0; i < 3; i++) {
        bool found = false;
        for (j = 0; j < node->handler_count; j++) {
            if (node->handlers[j].sys_msg_id == ids[i]) found = true;
        }
        if (!found) needed++;
    }
    if (node->handler_count + needed > SF_NODE_MAX_HANDLERS || node->poller_count >= SF_NODE_MAX_POLLERS) {
        return false;
    }
    memset(r, 0, sizeof(*r));
    r->node = node;
    sf_node_register(node, SF_SYSTEM_LINK_TEST_START_MSG_ID, _sf_link_test_on_start, r, cap);
    sf_node_register(node, SF_SYSTEM_LINK_TEST_DATA_MSG_ID, _sf_link_test_on_data, r, cap);
    sf_node_register(node, SF_SYSTEM_LINK_TEST_STOP_MSG_ID, _sf_link_test_on_stop, r, cap);
    sf_node_add_poller(node, _sf_link_test_poll, r);
    return true;
}

#ifdef __cplusplus
}
#endif
