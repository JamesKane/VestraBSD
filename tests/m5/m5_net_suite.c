/* SPDX-License-Identifier: BSD-2-Clause */
/* Copyright (c) 2026, James R Kane */
/*
 * VestraBSD M5 Network Conformance, Dual-VM TCP Transfer, & Unbind Suite.
 *
 * Modes:
 *   m5_net_suite [--with-gw]      Loopback TCPv4/v6 (CUBIC + NewReno), ECONNREFUSED,
 *                                 /dev/bpf, and gateway UDPv4/v6 echo checks.
 *   m5_net_suite --tcp-serve <port> <bytes>
 *   m5_net_suite --tcp-send <ip> <port> <bytes> <cc>
 *   m5_net_suite --unbind-check <ip> <port>
 */

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <net/bpf.h>
#include <net/if.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/sysctl.h>
#include <unistd.h>

static uint64_t fnv1a_update(uint64_t h, const uint8_t *p, size_t n) {
    for (size_t i = 0; i < n; i++) {
        h ^= p[i];
        h *= 1099511628211ULL;
    }
    return h;
}

static void fill_pattern(uint8_t *buf, size_t n, uint64_t offset) {
    for (size_t i = 0; i < n; i++) {
        uint64_t idx = offset + i;
        buf[i] = (uint8_t)((idx * 131U + (idx >> 7) * 17U + 0x5aU) & 0xffU);
    }
}

static int send_all(int fd, const uint8_t *buf, size_t n) {
    size_t done = 0;
    while (done < n) {
        ssize_t w = send(fd, buf + done, n - done, 0);
        if (w < 0) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        if (w == 0) {
            return -1;
        }
        done += (size_t)w;
    }
    return 0;
}

static int recv_all(int fd, uint8_t *buf, size_t n) {
    size_t done = 0;
    while (done < n) {
        ssize_t r = recv(fd, buf + done, n - done, 0);
        if (r < 0) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        if (r == 0) {
            return -1;
        }
        done += (size_t)r;
    }
    return 0;
}

static int run_tcp_serve(uint16_t port, size_t total_bytes) {
    int ls = socket(AF_INET, SOCK_STREAM, 0);
    if (ls < 0) {
        perror("socket");
        return 1;
    }
    int one = 1;
    (void)setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in sin = { 0 };
    sin.sin_len = sizeof(sin);
    sin.sin_family = AF_INET;
    sin.sin_port = htons(port);
    sin.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(ls, (struct sockaddr *)&sin, sizeof(sin)) != 0 || listen(ls, 8) != 0) {
        perror("bind/listen");
        close(ls);
        return 1;
    }
    printf("TCP_SERVE_READY port=%u\n", (unsigned)port);
    fflush(stdout);

    int c = accept(ls, NULL, NULL);
    if (c < 0) {
        perror("accept");
        close(ls);
        return 1;
    }
    uint8_t *buf = malloc(total_bytes);
    if (buf == NULL) {
        close(c);
        close(ls);
        return 1;
    }
    if (recv_all(c, buf, total_bytes) != 0) {
        fprintf(stderr, "tcp-serve: recv failed (errno=%d)\n", errno);
        free(buf);
        close(c);
        close(ls);
        return 1;
    }
    uint64_t h = fnv1a_update(14695981039346656037ULL, buf, total_bytes);
    if (send_all(c, buf, total_bytes) != 0) {
        fprintf(stderr, "tcp-serve: send failed (errno=%d)\n", errno);
        free(buf);
        close(c);
        close(ls);
        return 1;
    }
    shutdown(c, SHUT_WR);
    uint8_t drain[16];
    (void)recv(c, drain, sizeof(drain), 0);
    free(buf);
    close(c);
    close(ls);
    printf("TCP_SERVE_OK bytes=%zu hash=%016llx\n", total_bytes, (unsigned long long)h);
    fflush(stdout);
    return 0;
}

static int run_tcp_send(const char *ip, uint16_t port, size_t total_bytes, const char *cc) {
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) {
        perror("socket");
        return 1;
    }
    if (cc != NULL && cc[0] != '\0') {
        if (setsockopt(s, IPPROTO_TCP, TCP_CONGESTION, cc, (socklen_t)strlen(cc)) != 0) {
            perror("setsockopt TCP_CONGESTION");
            close(s);
            return 1;
        }
    }
    struct sockaddr_in sin = { 0 };
    sin.sin_len = sizeof(sin);
    sin.sin_family = AF_INET;
    sin.sin_port = htons(port);
    inet_pton(AF_INET, ip, &sin.sin_addr);
    if (connect(s, (struct sockaddr *)&sin, sizeof(sin)) != 0) {
        perror("connect");
        close(s);
        return 1;
    }
    uint8_t *tx = malloc(total_bytes);
    uint8_t *rx = malloc(total_bytes);
    if (tx == NULL || rx == NULL) {
        free(tx);
        free(rx);
        close(s);
        return 1;
    }
    fill_pattern(tx, total_bytes, 0);
    uint64_t expected_h = fnv1a_update(14695981039346656037ULL, tx, total_bytes);
    if (send_all(s, tx, total_bytes) != 0) {
        fprintf(stderr, "tcp-send: send failed (errno=%d)\n", errno);
        free(tx);
        free(rx);
        close(s);
        return 1;
    }
    if (recv_all(s, rx, total_bytes) != 0) {
        fprintf(stderr, "tcp-send: recv failed (errno=%d)\n", errno);
        free(tx);
        free(rx);
        close(s);
        return 1;
    }
    uint64_t got_h = fnv1a_update(14695981039346656037ULL, rx, total_bytes);
    int eq = (memcmp(tx, rx, total_bytes) == 0 && got_h == expected_h) ? 0 : 1;
    free(tx);
    free(rx);
    close(s);
    if (eq != 0) {
        fprintf(stderr, "tcp-send: hash mismatch exp=%016llx got=%016llx\n",
                (unsigned long long)expected_h, (unsigned long long)got_h);
        return 1;
    }
    printf("TCP_SEND_OK bytes=%zu cc=%s hash=%016llx\n", total_bytes, cc ? cc : "default",
           (unsigned long long)got_h);
    fflush(stdout);
    return 0;
}

typedef struct {
    int ls;
    size_t nbytes;
    int rc;
} lo_srv_arg_t;

static void *lo_tcp_srv_thread(void *vp) {
    lo_srv_arg_t *a = (lo_srv_arg_t *)vp;
    int c = accept(a->ls, NULL, NULL);
    if (c < 0) {
        a->rc = 1;
        return NULL;
    }
    uint8_t *buf = malloc(a->nbytes);
    if (buf == NULL || recv_all(c, buf, a->nbytes) != 0 || send_all(c, buf, a->nbytes) != 0) {
        a->rc = 1;
    } else {
        a->rc = 0;
    }
    free(buf);
    close(c);
    return NULL;
}

static int test_loopback_tcp(int af, const char *cc) {
    int ls = socket(af, SOCK_STREAM, 0);
    if (ls < 0) {
        return 1;
    }
    int one = 1;
    (void)setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    uint16_t port = 0;
    if (af == AF_INET) {
        struct sockaddr_in sin = { 0 };
        sin.sin_len = sizeof(sin);
        sin.sin_family = AF_INET;
        sin.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        if (bind(ls, (struct sockaddr *)&sin, sizeof(sin)) != 0 || listen(ls, 4) != 0) {
            close(ls);
            return 1;
        }
        socklen_t sl = sizeof(sin);
        if (getsockname(ls, (struct sockaddr *)&sin, &sl) != 0) {
            close(ls);
            return 1;
        }
        port = ntohs(sin.sin_port);
    } else {
        struct sockaddr_in6 sin6 = { 0 };
        sin6.sin6_len = sizeof(sin6);
        sin6.sin6_family = AF_INET6;
        sin6.sin6_addr = in6addr_loopback;
        if (bind(ls, (struct sockaddr *)&sin6, sizeof(sin6)) != 0 || listen(ls, 4) != 0) {
            close(ls);
            return 1;
        }
        socklen_t sl = sizeof(sin6);
        if (getsockname(ls, (struct sockaddr *)&sin6, &sl) != 0) {
            close(ls);
            return 1;
        }
        port = ntohs(sin6.sin6_port);
    }

    size_t nbytes = 32768;
    lo_srv_arg_t arg = { .ls = ls, .nbytes = nbytes, .rc = 1 };
    pthread_t th;
    if (pthread_create(&th, NULL, lo_tcp_srv_thread, &arg) != 0) {
        close(ls);
        return 1;
    }

    int s = socket(af, SOCK_STREAM, 0);
    if (s < 0) {
        close(ls);
        pthread_join(th, NULL);
        return 1;
    }
    int nodelay = 1;
    (void)setsockopt(s, IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));
    if (cc != NULL) {
        if (setsockopt(s, IPPROTO_TCP, TCP_CONGESTION, cc, (socklen_t)strlen(cc)) != 0) {
            close(s);
            close(ls);
            pthread_join(th, NULL);
            return 1;
        }
    }
    int rc = -1;
    if (af == AF_INET) {
        struct sockaddr_in dst = { 0 };
        dst.sin_len = sizeof(dst);
        dst.sin_family = AF_INET;
        dst.sin_port = htons(port);
        dst.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        rc = connect(s, (struct sockaddr *)&dst, sizeof(dst));
    } else {
        struct sockaddr_in6 dst6 = { 0 };
        dst6.sin6_len = sizeof(dst6);
        dst6.sin6_family = AF_INET6;
        dst6.sin6_port = htons(port);
        dst6.sin6_addr = in6addr_loopback;
        rc = connect(s, (struct sockaddr *)&dst6, sizeof(dst6));
    }
    int fail = 1;
    if (rc == 0) {
        uint8_t *tx = malloc(nbytes);
        uint8_t *rx = malloc(nbytes);
        if (tx != NULL && rx != NULL) {
            fill_pattern(tx, nbytes, 123);
            if (send_all(s, tx, nbytes) == 0 && recv_all(s, rx, nbytes) == 0 &&
                memcmp(tx, rx, nbytes) == 0) {
                fail = 0;
            }
        }
        free(tx);
        free(rx);
    }
    close(s);
    pthread_join(th, NULL);
    close(ls);
    return (fail == 0 && arg.rc == 0) ? 0 : 1;
}

static int test_udp_echo(int af, const char *ip, uint16_t port) {
    int s = socket(af, SOCK_DGRAM, 0);
    if (s < 0) {
        return 1;
    }
    struct timeval tv = { .tv_sec = 3, .tv_usec = 0 };
    (void)setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    const char *msg = "VESTRABSD_UDP_ECHO_CHECK";
    ssize_t w = -1;
    if (af == AF_INET) {
        struct sockaddr_in sin = { 0 };
        sin.sin_len = sizeof(sin);
        sin.sin_family = AF_INET;
        sin.sin_port = htons(port);
        inet_pton(AF_INET, ip, &sin.sin_addr);
        w = sendto(s, msg, strlen(msg), 0, (struct sockaddr *)&sin, sizeof(sin));
    } else {
        struct sockaddr_in6 sin6 = { 0 };
        sin6.sin6_len = sizeof(sin6);
        sin6.sin6_family = AF_INET6;
        sin6.sin6_port = htons(port);
        inet_pton(AF_INET6, ip, &sin6.sin6_addr);
        w = sendto(s, msg, strlen(msg), 0, (struct sockaddr *)&sin6, sizeof(sin6));
    }
    if (w != (ssize_t)strlen(msg)) {
        close(s);
        return 1;
    }
    char buf[128] = { 0 };
    ssize_t r = recvfrom(s, buf, sizeof(buf) - 1, 0, NULL, NULL);
    close(s);
    return (r == (ssize_t)strlen(msg) && strcmp(buf, msg) == 0) ? 0 : 1;
}

static int test_econnrefused(void) {
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) {
        return 1;
    }
    struct sockaddr_in sin = { 0 };
    sin.sin_len = sizeof(sin);
    sin.sin_family = AF_INET;
    sin.sin_port = htons(1);
    sin.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int rc = connect(s, (struct sockaddr *)&sin, sizeof(sin));
    int e = errno;
    close(s);
    return (rc < 0 && e == ECONNREFUSED) ? 0 : 1;
}

static int test_bpf_device(void) {
    int fd = open("/dev/bpf", O_RDWR);
    if (fd < 0) {
        return 1;
    }
    struct bpf_version bv = { 0 };
    if (ioctl(fd, BIOCVERSION, &bv) != 0 || bv.bv_major != BPF_MAJOR_VERSION) {
        close(fd);
        return 1;
    }
    struct ifreq ifr = { 0 };
    strlcpy(ifr.ifr_name, "vtnet0", sizeof(ifr.ifr_name));
    if (ioctl(fd, BIOCSETIF, &ifr) != 0) {
        strlcpy(ifr.ifr_name, "lo0", sizeof(ifr.ifr_name));
        if (ioctl(fd, BIOCSETIF, &ifr) != 0) {
            close(fd);
            return 1;
        }
    }
    u_int imm = 1;
    (void)ioctl(fd, BIOCIMMEDIATE, &imm);
    struct bpf_insn pass_all = BPF_STMT(BPF_RET | BPF_K, 65535);
    struct bpf_program prog = { .bf_len = 1, .bf_insns = &pass_all };
    if (ioctl(fd, BIOCSETF, &prog) != 0) {
        close(fd);
        return 1;
    }
    close(fd);
    return 0;
}

static int run_unbind_check(const char *ip, uint16_t port) {
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) {
        return 1;
    }
    struct sockaddr_in sin = { 0 };
    sin.sin_len = sizeof(sin);
    sin.sin_family = AF_INET;
    sin.sin_port = htons(port);
    inet_pton(AF_INET, ip, &sin.sin_addr);
    if (connect(s, (struct sockaddr *)&sin, sizeof(sin)) != 0) {
        perror("unbind: connect");
        close(s);
        return 1;
    }
    /* Trigger forced vtnet0 lease unbind while TCP connection is active! */
    int32_t trig = 1;
    int32_t rem = 999;
    size_t remlen = sizeof(rem);
    if (sysctlbyname("net.vestrabsd.vtnet_unbind", &rem, &remlen, &trig, sizeof(trig)) != 0) {
        fprintf(stderr, "unbind: sysctl net.vestrabsd.vtnet_unbind failed: %s\n", strerror(errno));
        close(s);
        return 1;
    }
    uint8_t buf[16];
    ssize_t r = recv(s, buf, sizeof(buf), 0);
    int rerr = errno;
    close(s);
    if (rem != 0) {
        fprintf(stderr, "unbind: lease ledger not empty: rem=%d\n", rem);
        return 1;
    }
    if (r > 0) {
        fprintf(stderr, "unbind: expected connection abort, got %zd bytes\n", r);
        return 1;
    }
    printf("NET_UNBIND_OK ledger_rem=%d recv_rc=%zd errno=%d\n", rem, r, rerr);
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 4 && strcmp(argv[1], "--tcp-serve") == 0) {
        return run_tcp_serve((uint16_t)atoi(argv[2]), (size_t)strtoull(argv[3], NULL, 10));
    }
    if (argc >= 6 && strcmp(argv[1], "--tcp-send") == 0) {
        return run_tcp_send(argv[2], (uint16_t)atoi(argv[3]),
                            (size_t)strtoull(argv[4], NULL, 10), argv[5]);
    }
    if (argc >= 4 && strcmp(argv[1], "--unbind-check") == 0) {
        return run_unbind_check(argv[2], (uint16_t)atoi(argv[3]));
    }

    int fail = 0;
    int r1 = test_loopback_tcp(AF_INET, "cubic");
    printf("M5_TCP4_CUBIC=%s\n", r1 == 0 ? "OK" : "FAIL");
    fail += r1;

    int r2 = test_loopback_tcp(AF_INET, "newreno");
    printf("M5_TCP4_NEWRENO=%s\n", r2 == 0 ? "OK" : "FAIL");
    fail += r2;

    int r3 = test_loopback_tcp(AF_INET6, "cubic");
    printf("M5_TCP6_CUBIC=%s\n", r3 == 0 ? "OK" : "FAIL");
    fail += r3;

    int r4 = test_econnrefused();
    printf("M5_ECONNREFUSED=%s\n", r4 == 0 ? "OK" : "FAIL");
    fail += r4;

    int r5 = test_bpf_device();
    printf("M5_BPF_DEV=%s\n", r5 == 0 ? "OK" : "FAIL");
    fail += r5;

    if (argc >= 2 && strcmp(argv[1], "--with-gw") == 0) {
        int r6 = test_udp_echo(AF_INET, "10.0.2.2", 7777);
        printf("M5_UDP4_GW=%s\n", r6 == 0 ? "OK" : "FAIL");
        fail += r6;

        int r7 = test_udp_echo(AF_INET6, "fd00:5642::2", 7777);
        printf("M5_UDP6_GW=%s\n", r7 == 0 ? "OK" : "FAIL");
        fail += r7;
    }

    return fail == 0 ? 0 : 1;
}
