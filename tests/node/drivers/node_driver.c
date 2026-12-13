/* C node driver: replays a node script from stdin and prints the transcript.
 *
 * The script and transcript formats are specified in tests/node/README.md; every language's
 * driver must print the same transcript for the same script (tests/test_node_cross_lang.py).
 * With the argument `push_byte` the node is fed byte by byte (sf_node_push_byte) instead of
 * through sf_node_feed; the transcript must not change. The C runtime has responders only: the
 * initiator commands (probe, ping, expire, latency, runner, linktest_start, linktest_stop) are
 * rejected, and the scripts that use them start with `# requires: initiator`. */
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sf_link_test.h"
#include "sf_node.h"

/* Application messages: id -> (size, magic1, magic2), as in tests/fuzz/corpus.py. */
static const struct { uint16_t id; size_t size; uint8_t m1, m2; } TABLE[] = {
    {1, 8, 11, 22}, {2, 32, 33, 44}, {3, 100, 55, 66}, {4, 1, 77, 88}, {5, 200, 99, 111},
};

static bool get_info(uint16_t id, message_info_t* info) {
    for (size_t i = 0; i < sizeof(TABLE) / sizeof(TABLE[0]); i++) {
        if (TABLE[i].id == id) {
            info->size = info->base_size = info->min_size = TABLE[i].size;
            info->magic1 = TABLE[i].m1;
            info->magic2 = TABLE[i].m2;
            return true;
        }
    }
    return false;
}

static const profile_config_t* pick(const char* name) {
    if (!strcmp(name, "standard")) return &PROFILE_STANDARD_CONFIG;
    if (!strcmp(name, "sensor")) return &PROFILE_SENSOR_CONFIG;
    if (!strcmp(name, "ipc")) return &PROFILE_IPC_CONFIG;
    if (!strcmp(name, "bulk")) return &PROFILE_BULK_CONFIG;
    if (!strcmp(name, "network")) return &PROFILE_NETWORK_CONFIG;
    return NULL;
}

static void die(const char* what, const char* arg) {
    fprintf(stderr, "node_driver: %s %s\n", what, arg ? arg : "");
    exit(2);
}

/* ---- output ---- */

static void print_hex(const uint8_t* d, size_t n) {
    for (size_t i = 0; i < n; i++) printf("%02x", d[i]);
}

/* Application frames are printed after the feed that completed them, as `feed` returns them
 * in Python; they are collected here meanwhile. */
static char* pending;
static size_t pending_len, pending_cap;

static void pend(const char* s, size_t n) {
    if (pending_len + n + 1 > pending_cap) {
        pending_cap = (pending_len + n + 1) * 2;
        pending = (char*)realloc(pending, pending_cap);
        if (!pending) die("out of memory", NULL);
    }
    memcpy(pending + pending_len, s, n);
    pending_len += n;
    pending[pending_len] = 0;
}

static void on_frame(void* ctx, const frame_msg_info_t* f) {
    char head[32];
    (void)ctx;
    pend(head, (size_t)snprintf(head, sizeof head, "app %u ", (unsigned)f->msg_id));
    for (size_t i = 0; i < f->msg_len; i++) {
        char hx[3];
        snprintf(hx, sizeof hx, "%02x", f->msg_data[i]);
        pend(hx, 2);
    }
    pend("\n", 1);
}

static int fail_writes;

static bool write_cb(void* ctx, const uint8_t* data, size_t len) {
    (void)ctx;
    if (fail_writes > 0) {
        fail_writes--;
        printf("blocked ");
        print_hex(data, len);
        printf("\n");
        return false;
    }
    printf("tx ");
    print_hex(data, len);
    printf("\n");
    return true;
}

static void on_peer_up(void* ctx, const sf_peer_t* p) {
    (void)ctx;
    printf("event peer_up %u %u\n", p->sys_id, p->comp_id);
}

static void on_peer_down(void* ctx, const sf_peer_t* p) {
    (void)ctx;
    printf("event peer_down %u %u\n", p->sys_id, p->comp_id);
}

static void on_restart(void* ctx, const sf_peer_t* p) {
    (void)ctx;
    printf("event restart %u %u %" PRIu32 " %" PRIu32 "\n", p->sys_id, p->comp_id, p->counter, p->uptime_ms);
}

static void on_state_change(void* ctx, const sf_peer_t* p, uint8_t old) {
    (void)ctx;
    printf("event state_change %u %u %u %u\n", p->sys_id, p->comp_id, old, p->state);
}

static void on_schema_mismatch(void* ctx, const sf_peer_t* p, uint32_t h) {
    (void)ctx;
    printf("event schema_mismatch %u %u 0x%08" PRIx32 "\n", p->sys_id, p->comp_id, h);
}

static void on_link_stats(void* ctx, const sf_peer_t* p, const SfSystemLinkStats* s) {
    (void)ctx;
    printf("event link_stats %u %u %" PRIu64 " %" PRIu64 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32
           " %" PRIu32 " %" PRIu32 "\n",
           p->sys_id, p->comp_id, s->rx_bytes, s->tx_bytes, s->rx_frames, s->tx_frames, s->crc_failures,
           s->sync_recoveries, s->seq_gaps, s->len_errors);
}

/* ---- parsing ---- */

static uint64_t num(const char* s) {
    char* end;
    uint64_t v = (uint64_t)strtoull(s, &end, 0);
    if (end == s || *end) die("bad number", s);
    return v;
}

static int hexval(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* Decode the hex digits of words[0..n) (concatenated) into out; returns the byte count. */
static size_t unhex(char** words, int n, uint8_t* out) {
    size_t len = 0;
    int hi = -1;
    for (int w = 0; w < n; w++) {
        for (const char* c = words[w]; *c; c++) {
            int v = hexval(*c);
            if (v < 0) die("bad hex", words[w]);
            if (hi < 0) {
                hi = v;
            } else {
                out[len++] = (uint8_t)(hi << 4 | v);
                hi = -1;
            }
        }
    }
    if (hi >= 0) die("odd hex length", NULL);
    return len;
}

/* key=value settings; a key not given keeps its default. */
typedef struct {
    bool given;
    uint64_t sys, comp, wire_hash;
    uint64_t interval, k, stats_every, node_type, max_peers, enabled;
} settings_t;

static void settings_defaults(settings_t* s) {
    memset(s, 0, sizeof *s);
    s->interval = 1000;
    s->k = 3;
    s->max_peers = 16;
    s->enabled = 1;
}

/* A node or heartbeat line replaces the earlier one (keys not given take their defaults). */
static void kv(char** words, int n, settings_t* s, bool heartbeat) {
    settings_defaults(s);
    s->given = true;
    for (int i = 0; i < n; i++) {
        char* eq = strchr(words[i], '=');
        if (!eq) die("bad key=value", words[i]);
        *eq = 0;
        uint64_t v = num(eq + 1);
        const char* key = words[i];
        if (!heartbeat && !strcmp(key, "sys")) s->sys = v;
        else if (!heartbeat && !strcmp(key, "comp")) s->comp = v;
        else if (!heartbeat && !strcmp(key, "wire_hash")) s->wire_hash = v;
        else if (heartbeat && !strcmp(key, "interval")) s->interval = v;
        else if (heartbeat && !strcmp(key, "k")) s->k = v;
        else if (heartbeat && !strcmp(key, "stats_every")) s->stats_every = v;
        else if (heartbeat && !strcmp(key, "node_type")) s->node_type = v;
        else if (heartbeat && !strcmp(key, "max_peers")) s->max_peers = v;
        else if (heartbeat && !strcmp(key, "enabled")) s->enabled = v;
        else die("unknown key", key);
    }
}

static char* read_all(FILE* f, size_t* len) {
    size_t cap = 4096, n = 0;
    char* buf = (char*)malloc(cap);
    size_t got;
    if (!buf) die("out of memory", NULL);
    while ((got = fread(buf + n, 1, cap - n - 1, f)) > 0) {
        n += got;
        if (cap - n - 1 == 0) {
            cap *= 2;
            buf = (char*)realloc(buf, cap);
            if (!buf) die("out of memory", NULL);
        }
    }
    buf[n] = 0;
    *len = n;
    return buf;
}

int main(int argc, char** argv) {
    bool push_bytes = argc > 1 && !strcmp(argv[1], "push_byte");
    size_t script_len;
    char* script = read_all(stdin, &script_len);

    const profile_config_t* profile = &PROFILE_STANDARD_CONFIG;
    settings_t node_args, hb_args;
    settings_defaults(&node_args);
    settings_defaults(&hb_args);

    static uint8_t rx_buffer[2048];
    /* Fits every system message the profile can carry, as in the Python reference. */
    static uint8_t tx_buffer[SF_NODE_TX_BUF_FOR_TAIL(SF_SYSTEM_FRAME_MAX_TAIL)];
    static sf_link_test_responder_t responder;
    bool responder_on = false;
    sf_peer_t* peers = NULL;
    sf_node_t* node = NULL;
    sf_node_callbacks_t cb = sf_node_callbacks_empty();
    cb.write = write_cb;
    cb.on_frame = on_frame;
    cb.on_peer_up = on_peer_up;
    cb.on_peer_down = on_peer_down;
    cb.on_restart = on_restart;
    cb.on_state_change = on_state_change;
    cb.on_schema_mismatch = on_schema_mismatch;
    cb.on_link_stats = on_link_stats;

    size_t words_cap = 16;
    char** words = (char**)malloc(words_cap * sizeof(char*));
    uint8_t* bytes = (uint8_t*)malloc(script_len / 2 + 1);
    if (!words || !bytes) die("out of memory", NULL);

    char* line = script;
    while (line && *line) {
        char* next = strchr(line, '\n');
        if (next) *next++ = 0;
        char* hash = strchr(line, '#');
        if (hash) *hash = 0;
        int n = 0;
        for (char* tok = strtok(line, " \t\r\v\f"); tok; tok = strtok(NULL, " \t\r\v\f")) {
            if ((size_t)n == words_cap) {
                words_cap *= 2;
                words = (char**)realloc(words, words_cap * sizeof(char*));
                if (!words) die("out of memory", NULL);
            }
            words[n++] = tok;
        }
        line = next;
        if (n == 0) continue;
        const char* cmd = words[0];
        char** args = words + 1;
        int nargs = n - 1;
        if (!strcmp(cmd, "profile")) {
            if (nargs < 1 || !(profile = pick(args[0]))) die("bad profile", nargs ? args[0] : NULL);
            continue;
        }
        if (!strcmp(cmd, "node")) {
            kv(args, nargs, &node_args, false);
            continue;
        }
        if (!strcmp(cmd, "heartbeat")) {
            /* As in the Python driver: a heartbeat line with no keys leaves sending off. */
            kv(args, nargs, &hb_args, true);
            hb_args.given = nargs > 0;
            continue;
        }
        if (node == NULL) {
            peers = (sf_peer_t*)calloc(hb_args.max_peers ? hb_args.max_peers : 1, sizeof(sf_peer_t));
            node = (sf_node_t*)malloc(sizeof(sf_node_t));
            if (!peers || !node) die("out of memory", NULL);
            sf_node_init(node, profile, get_info, rx_buffer, sizeof rx_buffer, peers, (size_t)hb_args.max_peers,
                         &cb, (uint8_t)node_args.sys, (uint8_t)node_args.comp, (uint32_t)node_args.wire_hash);
            node->heartbeat.enabled = hb_args.given && hb_args.enabled != 0;
            node->heartbeat.interval_ms = (uint16_t)hb_args.interval;
            node->heartbeat.node_type = (uint8_t)hb_args.node_type;
            node->heartbeat.stats_every = (uint32_t)hb_args.stats_every;
            node->heartbeat.timeout_factor = (uint32_t)hb_args.k;
            sf_node_set_tx_buffer(node, tx_buffer, sizeof tx_buffer);
        }
        if (!strcmp(cmd, "state")) {
            if (nargs < 1) die("state needs a value", NULL);
            sf_node_set_state(node, (uint8_t)num(args[0]));
        } else if (!strcmp(cmd, "feed")) {
            if (nargs < 1) die("feed needs a time", NULL);
            uint32_t now = (uint32_t)num(args[0]);
            size_t len = unhex(args + 1, nargs - 1, bytes);
            if (push_bytes) {
                for (size_t i = 0; i < len; i++) {
                    frame_msg_info_t f = sf_node_push_byte(node, bytes[i], now);
                    if (f.valid) on_frame(NULL, &f);
                }
            } else {
                sf_node_feed(node, bytes, len, now);
            }
            if (pending_len) {
                fputs(pending, stdout);
                pending_len = 0;
            }
        } else if (!strcmp(cmd, "poll")) {
            if (nargs < 1) die("poll needs a time", NULL);
            sf_node_poll(node, (uint32_t)num(args[0]));
        } else if (!strcmp(cmd, "writefail")) {
            if (nargs < 1) die("writefail needs a count", NULL);
            fail_writes = (int)num(args[0]);
        } else if (!strcmp(cmd, "send")) {
            if (nargs < 2) die("send needs an id and a payload", NULL);
            uint16_t id = (uint16_t)num(args[0]);
            size_t len = unhex(args + 1, 1, bytes);
            message_info_t info;
            if (!get_info(id, &info)) die("unknown message id", args[0]);
            if (len + 16 <= SF_NODE_TX_BUF) {
                sf_node_send(node, id, bytes, len);
            } else {
                uint8_t frame[512];
                sf_node_send_ext(node, frame, sizeof frame, id, bytes, len, len, info.magic1, info.magic2);
            }
        } else if (!strcmp(cmd, "clock_us")) {
            if (nargs < 1) die("clock_us needs a value", NULL);
            (void)num(args[0]);   /* only the initiators read it */
        } else if (!strcmp(cmd, "pingresp")) {
            if (nargs < 1) die("pingresp needs 0 or 1", NULL);
            node->respond_to_ping = num(args[0]) != 0;
        } else if (!strcmp(cmd, "linktest_responder")) {
            if (responder_on) die("linktest_responder given twice", NULL);
            if (!sf_link_test_responder_init(&responder, node)) die("no free handler slots", NULL);
            responder_on = true;
        } else if (!strcmp(cmd, "prbs")) {
            if (nargs < 4) die("prbs needs seed test_id seq n", NULL);
            size_t len = (size_t)num(args[3]);
            uint8_t* pattern = (uint8_t*)malloc(len ? len : 1);
            if (!pattern) die("out of memory", NULL);
            sf_prbs((uint32_t)num(args[0]), (uint32_t)num(args[1]), (uint32_t)num(args[2]), pattern, len);
            printf("prbs ");
            print_hex(pattern, len);
            printf("\n");
            free(pattern);
        } else if (!strcmp(cmd, "probe") || !strcmp(cmd, "ping") || !strcmp(cmd, "expire") ||
                   !strcmp(cmd, "latency") || !strcmp(cmd, "runner") || !strcmp(cmd, "linktest_start") ||
                   !strcmp(cmd, "linktest_stop")) {
            die("the C runtime has no initiator:", cmd);
        } else if (!strcmp(cmd, "peers")) {
            for (size_t i = 0; i < node->peer_count; i++) {
                const sf_peer_t* p = &node->peers[i];
                printf("peer %u %u %d %" PRIu32 " %" PRIu32 " %u %u 0x%08" PRIx32 " %u %u %" PRIu32 " %" PRIu32 "\n",
                       p->sys_id, p->comp_id, p->up ? 1 : 0, p->counter, p->uptime_ms, p->interval_ms, p->state,
                       p->wire_hash, p->node_type, p->flags, p->lost, p->last_ms);
            }
        } else {
            die("unknown command", cmd);
        }
    }
    if (node == NULL) {
        node = (sf_node_t*)malloc(sizeof(sf_node_t));
        if (!node) die("out of memory", NULL);
        sf_node_init(node, profile, get_info, rx_buffer, sizeof rx_buffer, NULL, 0, &cb,
                     (uint8_t)node_args.sys, (uint8_t)node_args.comp, (uint32_t)node_args.wire_hash);
    }
    sf_node_diagnostics_t d = sf_node_diagnostics(node);
    printf("diag %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu64 " %" PRIu32
           " %" PRIu64 " %" PRIu32 "\n",
           d.reader.cnt_crc_failures, d.reader.cnt_len_errors, d.reader.cnt_seq_gaps, d.reader.cnt_system_frames,
           d.reader.cnt_system_rejected, d.rx_frames, d.rx_bytes, d.tx_frames, d.tx_bytes, d.peers_dropped);
    free(node);
    free(peers);
    free(words);
    free(bytes);
    free(script);
    free(pending);
    return 0;
}
