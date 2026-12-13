/* C node harness: sf_node_harness <sys> <comp> <interval_ms> [k]
 *
 * Runs an sf_node_t on the Network profile with heartbeats enabled over binary stdin/stdout,
 * using the real monotonic clock, and prints its events on stderr (one line each, the node
 * driver's "event ..." format, tests/node/README.md). It answers Pings and serves link tests
 * (sf_link_test_responder_t), the Python harness's default mode; the C runtime has no
 * initiator, so the Python harness's latency/linktest modes are rejected. Used by
 * tests/harness/relay.py; mirrors tests/harness/py/sf_node_harness.py.
 *
 * POSIX: one thread, poll() on stdin with a 2 ms timeout. Windows: a reader thread feeds the
 * node under a critical section while the main thread polls every 2 ms. */
#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include <inttypes.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>

#include "sf_link_test.h"
#include "sf_node.h"

#ifdef _WIN32
#include <fcntl.h>
#include <io.h>
#include <windows.h>
#else
#include <errno.h>
#include <poll.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>
#endif

/* The harness only exchanges system messages: no application message is known. */
static bool no_app_messages(uint16_t msg_id, message_info_t* info) {
    (void)msg_id;
    (void)info;
    return false;
}

static bool write_frame(void* ctx, const uint8_t* data, size_t len) {
    (void)ctx;
    return fwrite(data, 1, len, stdout) == len && fflush(stdout) == 0;
}

static void event(const char* fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
    fflush(stderr);
}

static void on_peer_up(void* ctx, const sf_peer_t* p) {
    (void)ctx;
    event("event peer_up %u %u", p->sys_id, p->comp_id);
}

static void on_peer_down(void* ctx, const sf_peer_t* p) {
    (void)ctx;
    event("event peer_down %u %u", p->sys_id, p->comp_id);
}

static void on_restart(void* ctx, const sf_peer_t* p) {
    (void)ctx;
    event("event restart %u %u %" PRIu32 " %" PRIu32, p->sys_id, p->comp_id, p->counter, p->uptime_ms);
}

static void on_state_change(void* ctx, const sf_peer_t* p, uint8_t old) {
    (void)ctx;
    event("event state_change %u %u %u %u", p->sys_id, p->comp_id, old, p->state);
}

static void on_schema_mismatch(void* ctx, const sf_peer_t* p, uint32_t h) {
    (void)ctx;
    event("event schema_mismatch %u %u 0x%08" PRIx32, p->sys_id, p->comp_id, h);
}

static uint8_t rx_buffer[2048];
static uint8_t tx_buffer[SF_NODE_TX_BUF_FOR_TAIL(SF_SYSTEM_FRAME_MAX_TAIL)];
static sf_peer_t peers[16];
static sf_node_t node;
static sf_link_test_responder_t responder;

/* Milliseconds since start, wrapped to u32. */
#ifdef _WIN32
static ULONGLONG start_ticks;
static uint32_t now_ms(void) { return (uint32_t)(GetTickCount64() - start_ticks); }
#else
static struct timespec start_ts;
static uint32_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    int64_t ms = ((int64_t)ts.tv_sec - (int64_t)start_ts.tv_sec) * 1000 +
                 ((int64_t)ts.tv_nsec - (int64_t)start_ts.tv_nsec) / 1000000;
    return (uint32_t)ms;
}
#endif

#ifdef _WIN32
static CRITICAL_SECTION lock;
static volatile LONG done;

static DWORD WINAPI reader_thread(LPVOID arg) {
    uint8_t buf[4096];
    (void)arg;
    for (;;) {
        int n = _read(0, buf, (unsigned)sizeof(buf));
        if (n <= 0) break;
        EnterCriticalSection(&lock);
        sf_node_feed(&node, buf, (size_t)n, now_ms());
        LeaveCriticalSection(&lock);
    }
    InterlockedExchange(&done, 1);
    return 0;
}

static int run(void) {
    HANDLE thread;
    InitializeCriticalSection(&lock);
    thread = CreateThread(NULL, 0, reader_thread, NULL, 0, NULL);
    if (thread == NULL) return 1;
    event("ready");
    while (!InterlockedCompareExchange(&done, 0, 0)) {
        EnterCriticalSection(&lock);
        sf_node_poll(&node, now_ms());
        LeaveCriticalSection(&lock);
        Sleep(2);
    }
    WaitForSingleObject(thread, INFINITE);
    CloseHandle(thread);
    DeleteCriticalSection(&lock);
    return 0;
}
#else
static int run(void) {
    uint8_t buf[4096];
    uint32_t next_poll = now_ms();
    event("ready");
    for (;;) {
        uint32_t now = now_ms();
        int32_t wait = sf_u32_diff(next_poll, now);
        if (wait <= 0) {
            sf_node_poll(&node, now);
            next_poll = now + 2;
            wait = 2;
        }
        struct pollfd pfd;
        pfd.fd = 0;
        pfd.events = POLLIN;
        pfd.revents = 0;
        int r = poll(&pfd, 1, (int)wait);
        if (r < 0) {
            if (errno == EINTR) continue;
            return 1;
        }
        if (r > 0) {
            ssize_t n = read(0, buf, sizeof(buf));
            if (n < 0 && errno == EINTR) continue;
            if (n <= 0) return 0;  /* stdin ended */
            sf_node_feed(&node, buf, (size_t)n, now_ms());
        }
    }
}
#endif

int main(int argc, char** argv) {
    sf_node_callbacks_t cb;
    if (argc < 4 || argc > 5) {
        fprintf(stderr, "usage: sf_node_harness <sys> <comp> <interval_ms> [k]"
                        " (the C runtime has no latency/linktest initiator modes)\n");
        return 64;
    }
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
    start_ticks = GetTickCount64();
#else
    signal(SIGPIPE, SIG_IGN); /* a closed pipe makes write() fail instead of killing us */
    clock_gettime(CLOCK_MONOTONIC, &start_ts);
#endif

    cb = sf_node_callbacks_empty();
    cb.write = write_frame;
    cb.on_peer_up = on_peer_up;
    cb.on_peer_down = on_peer_down;
    cb.on_restart = on_restart;
    cb.on_state_change = on_state_change;
    cb.on_schema_mismatch = on_schema_mismatch;
    sf_node_init(&node, &PROFILE_NETWORK_CONFIG, no_app_messages, rx_buffer, sizeof rx_buffer, peers,
                 sizeof peers / sizeof peers[0], &cb, (uint8_t)atoi(argv[1]), (uint8_t)atoi(argv[2]), 0);
    node.heartbeat.enabled = true;
    node.heartbeat.interval_ms = (uint16_t)atoi(argv[3]);
    node.heartbeat.timeout_factor = argc > 4 ? (uint32_t)atoi(argv[4]) : 3;
    sf_node_set_state(&node, (uint8_t)NODE_STATE_ACTIVE);
    sf_node_set_tx_buffer(&node, tx_buffer, sizeof tx_buffer);
    if (!sf_link_test_responder_init(&responder, &node)) return 1;
    return run();
}
