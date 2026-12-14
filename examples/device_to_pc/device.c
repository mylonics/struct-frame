/*
 * The device side: firmware-style C with no SDK and no heap. It runs an sf_node_t (heartbeats,
 * Ping answers, peer tracking), streams Status telemetry every 100 ms and obeys SetMode
 * commands. UDP on localhost stands in for the radio or UART link.
 *
 *   struct-frame examples/device_to_pc/rover.sf --build-c --c-path out/c
 *   gcc -std=c11 -Iout/c examples/device_to_pc/device.c -o device      (Windows: add -lws2_32)
 *   ./device 9001 9000          # listen on 9001, send to the PC on 9000; see pc.py
 *
 * It exits 0 after reporting three Status messages in DRIVE mode, or 1 after 15 seconds.
 */
#if !defined(_WIN32) && !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sf_node.h"
#include "structframe_all.h" /* every package, and their combined STRUCTFRAME_ALL_WIRE_HASH */

#ifdef _WIN32
#include <winsock2.h>
#include <windows.h>
typedef SOCKET socket_t;
static uint32_t now_ms(void) { return (uint32_t)GetTickCount64(); }
#else
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
typedef int socket_t;
#define closesocket close
static uint32_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)((uint64_t)ts.tv_sec * 1000u + (uint64_t)ts.tv_nsec / 1000000u);
}
#endif

static socket_t sock;
static struct sockaddr_in pc_addr;
static RoverMode mode = MODE_IDLE;

/* The node sends every frame (heartbeats, Pong answers, our telemetry) through this. */
static bool udp_write(void* ctx, const uint8_t* data, size_t len) {
    (void)ctx;
    return sendto(sock, (const char*)data, (int)len, 0, (const struct sockaddr*)&pc_addr,
                  sizeof pc_addr) == (int)len;
}

/* Application frames the node received (system messages never reach here). */
static void on_frame(void* ctx, const frame_msg_info_t* frame) {
    (void)ctx;
    if (frame->valid && frame->msg_id == ROVER_SET_MODE_MSG_ID) {
        RoverSetMode cmd;
        RoverSetMode_deserialize(frame->msg_data, frame->msg_len, &cmd);
        mode = cmd.mode;
        printf("device: mode set to %s\n", mode == MODE_DRIVE ? "DRIVE" : "IDLE");
        fflush(stdout);
    }
}

static void on_peer_up(void* ctx, const sf_peer_t* peer) {
    (void)ctx;
    printf("device: PC is up (sys %u comp %u)\n", peer->sys_id, peer->comp_id);
    fflush(stdout);
}

int main(int argc, char** argv) {
    static uint8_t rx_buffer[512];
    static sf_peer_t peers[4];
    static sf_node_t node;
    if (argc != 3) {
        fprintf(stderr, "usage: device <listen_port> <pc_port>\n");
        return 64;
    }
#ifdef _WIN32
    WSADATA wsa;
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) return 1;
#endif
    sock = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in local;
    memset(&local, 0, sizeof local);
    local.sin_family = AF_INET;
    local.sin_addr.s_addr = inet_addr("127.0.0.1");
    local.sin_port = htons((uint16_t)atoi(argv[1]));
    if (bind(sock, (const struct sockaddr*)&local, sizeof local) != 0) {
        perror("bind");
        return 1;
    }
    memset(&pc_addr, 0, sizeof pc_addr);
    pc_addr.sin_family = AF_INET;
    pc_addr.sin_addr.s_addr = inet_addr("127.0.0.1");
    pc_addr.sin_port = htons((uint16_t)atoi(argv[2]));

    /* System id 2: the PC is 1. The Network profile carries the sender's ids in every frame. */
    sf_node_callbacks_t cb = sf_node_callbacks_empty();
    cb.write = udp_write;
    cb.on_frame = on_frame;
    cb.on_peer_up = on_peer_up;
    sf_node_init(&node, &PROFILE_NETWORK_CONFIG, rover_get_message_info, rx_buffer, sizeof rx_buffer,
                 peers, sizeof peers / sizeof peers[0], &cb, 2, 1, STRUCTFRAME_ALL_WIRE_HASH);
    node.heartbeat.enabled = true;
    node.heartbeat.interval_ms = 200;
    sf_node_set_state(&node, (uint8_t)NODE_STATE_ACTIVE);

    uint32_t start = now_ms(), next_status = start;
    float battery = 12.6f;
    int drive_reports = 0;
    printf("device: running\n");
    fflush(stdout);
    while (sf_u32_diff(now_ms(), start) < 15000) {
        /* Wait up to 10 ms for a datagram from the PC. */
        fd_set fds;
        FD_ZERO(&fds);
        FD_SET(sock, &fds);
        struct timeval tv = {0, 10000};
        if (select((int)sock + 1, &fds, NULL, NULL, &tv) > 0) {
            uint8_t buf[512];
            int n = (int)recv(sock, (char*)buf, (int)sizeof buf, 0);
            if (n > 0) sf_node_feed(&node, buf, (size_t)n, now_ms());
        }
        uint32_t now = now_ms();
        sf_node_poll(&node, now);  /* heartbeats and peer timeouts */
        if (sf_u32_diff(now, next_status) >= 0) {
            next_status = now + 100;
            RoverStatus status = {.uptime_ms = now - start, .battery_v = battery, .mode = mode};
            uint8_t payload[ROVER_STATUS_MAX_SIZE];
            size_t size = RoverStatus_serialize(&status, payload);
            /* Through the node, so telemetry shares its sequence numbers and sender ids. */
            sf_node_send(&node, ROVER_STATUS_MSG_ID, payload, size);
            battery -= 0.001f;
            if (mode == MODE_DRIVE && ++drive_reports == 3) {
                printf("device: reported DRIVE three times, done\n");
                closesocket(sock);
                return 0;
            }
        }
    }
    printf("device: timed out\n");
    closesocket(sock);
    return 1;
}
