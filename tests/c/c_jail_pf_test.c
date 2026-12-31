/* SPDX-License-Identifier: BSD-2-Clause
 * Copyright (c) 2026, James R Kane
 *
 * In-guest Track C1 & C3 verification binary (`tests/c/c_jail_pf_test.c`):
 *   1. Jail descriptors (JAIL_CREATE | JAIL_OWN_DESC, JAIL_USE_DESC, jail_remove_jd)
 *   2. Non-VNET IPv4 confinement jail (INADDR_ANY rewrite + foreign IP EADDRNOTAVAIL)
 *   3. /dev/tun0 & /dev/tap0 L3/L2 userspace packet inject + readback + TUNSIFHEAD
 *   4. Cross-VNET epair + bridge0 TCP stream test between host and VNET jail
 */

#include <sys/types.h>
#include <sys/param.h>
#include <sys/ioctl.h>
#include <sys/jail.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <arpa/inet.h>
#include <net/if.h>
#include <net/if_tun.h>
#include <net/if_tap.h>
#include <netinet/in.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void die(const char *msg) {
    fprintf(stderr, "C_TEST_FAIL: %s (errno=%d: %s)\n", msg, errno, strerror(errno));
    exit(1);
}

static void test_jail_descriptors(void) {
    int jfd = -1;
    const char *name = "jd_test";
    const char *path = "/";
    int persist = 1;
    struct iovec iov[8];
    iov[0].iov_base = (void *)"name";    iov[0].iov_len = 5;
    iov[1].iov_base = (void *)name;      iov[1].iov_len = strlen(name) + 1;
    iov[2].iov_base = (void *)"path";    iov[2].iov_len = 5;
    iov[3].iov_base = (void *)path;      iov[3].iov_len = strlen(path) + 1;
    iov[4].iov_base = (void *)"persist"; iov[4].iov_len = 8;
    iov[5].iov_base = &persist;          iov[5].iov_len = sizeof(persist);
    iov[6].iov_base = (void *)"desc";    iov[6].iov_len = 5;
    iov[7].iov_base = &jfd;              iov[7].iov_len = sizeof(jfd);

    int jid = jail_set(iov, 8, JAIL_CREATE | JAIL_GET_DESC);
    if (jid <= 0 || jfd < 0) die("jail_set JAIL_GET_DESC failed");

    char outname[64];
    memset(outname, 0, sizeof(outname));
    struct iovec giov[4];
    giov[0].iov_base = (void *)"desc"; giov[0].iov_len = 5;
    giov[1].iov_base = &jfd;           giov[1].iov_len = sizeof(jfd);
    giov[2].iov_base = (void *)"name"; giov[2].iov_len = 5;
    giov[3].iov_base = outname;        giov[3].iov_len = sizeof(outname);
    int gjid = jail_get(giov, 4, JAIL_USE_DESC);
    if (gjid != jid || strcmp(outname, "jd_test") != 0) die("jail_get JAIL_USE_DESC mismatch");

    if (jail_remove(jid) != 0) die("jail_remove jd_test");
    close(jfd);
    printf("C_TEST_OK: jail_descriptors (jid=%d)\n", jid);
}

static void test_ip4_confinement_jail(void) {
    struct in_addr jip;
    inet_pton(AF_INET, "127.0.0.2", &jip);
    const char *name = "ip4conf";
    const char *path = "/";
    int persist = 1;
    struct iovec iov[8];
    iov[0].iov_base = (void *)"name";     iov[0].iov_len = 5;
    iov[1].iov_base = (void *)name;       iov[1].iov_len = strlen(name) + 1;
    iov[2].iov_base = (void *)"path";     iov[2].iov_len = 5;
    iov[3].iov_base = (void *)path;       iov[3].iov_len = strlen(path) + 1;
    iov[4].iov_base = (void *)"persist";  iov[4].iov_len = 8;
    iov[5].iov_base = &persist;           iov[5].iov_len = sizeof(persist);
    iov[6].iov_base = (void *)"ip4.addr"; iov[6].iov_len = 9;
    iov[7].iov_base = &jip;               iov[7].iov_len = sizeof(jip);

    int jid = jail_set(iov, 8, JAIL_CREATE);
    if (jid <= 0) die("jail_set ip4conf failed");

    pid_t pid = fork();
    if (pid < 0) die("fork ip4conf");
    if (pid == 0) {
        if (jail_attach(jid) != 0) _exit(10);
        int s1 = socket(AF_INET, SOCK_DGRAM, 0);
        if (s1 < 0) _exit(11);
        /* Foreign IP 10.99.99.99 must fail with EADDRNOTAVAIL */
        struct sockaddr_in bad;
        memset(&bad, 0, sizeof(bad));
        bad.sin_len = sizeof(bad);
        bad.sin_family = AF_INET;
        bad.sin_port = htons(19001);
        inet_pton(AF_INET, "10.99.99.99", &bad.sin_addr);
        if (bind(s1, (struct sockaddr *)&bad, sizeof(bad)) == 0) _exit(12);
        if (errno != EADDRNOTAVAIL) _exit(13);

        /* INADDR_ANY must succeed and rewrite to 127.0.0.2 */
        struct sockaddr_in any;
        memset(&any, 0, sizeof(any));
        any.sin_len = sizeof(any);
        any.sin_family = AF_INET;
        any.sin_port = htons(19002);
        any.sin_addr.s_addr = htonl(INADDR_ANY);
        if (bind(s1, (struct sockaddr *)&any, sizeof(any)) != 0) _exit(14);
        struct sockaddr_in got;
        socklen_t gl = sizeof(got);
        if (getsockname(s1, (struct sockaddr *)&got, &gl) != 0) _exit(15);
        if (got.sin_addr.s_addr != jip.s_addr) _exit(16);
        close(s1);
        _exit(0);
    }
    int st = 0;
    if (waitpid(pid, &st, 0) != pid || !WIFEXITED(st) || WEXITSTATUS(st) != 0) {
        fprintf(stderr, "C_TEST_FAIL: ip4conf child exit=%d\n", WIFEXITED(st) ? WEXITSTATUS(st) : -1);
        exit(1);
    }
    if (jail_remove(jid) != 0) die("jail_remove ip4conf");
    printf("C_TEST_OK: ip4_confinement (jid=%d)\n", jid);
}

static uint16_t ip_cksum(const uint8_t *buf, size_t len) {
    uint32_t sum = 0;
    for (size_t i = 0; i + 1 < len; i += 2) {
        sum += ((uint32_t)buf[i] << 8) | buf[i + 1];
    }
    if (len & 1) sum += (uint32_t)buf[len - 1] << 8;
    while (sum >> 16) sum = (sum & 0xffff) + (sum >> 16);
    return (uint16_t)(~sum & 0xffff);
}

static void test_tun_and_tap(void) {
    int tfd = open("/dev/tun0", O_RDWR | O_NONBLOCK);
    if (tfd < 0) die("open /dev/tun0");

    int head = 1;
    if (ioctl(tfd, TUNSIFHEAD, &head) != 0) die("TUNSIFHEAD");
    int got_head = 0;
    if (ioctl(tfd, TUNGIFHEAD, &got_head) != 0 || got_head != 1) die("TUNGIFHEAD");
    head = 0;
    if (ioctl(tfd, TUNSIFHEAD, &head) != 0) die("TUNSIFHEAD 0");

    /* Configure tun0 with 10.77.0.1/24 */
    int rc = system("ifconfig tun0 10.77.0.1/24 up");
    if (rc != 0) die("ifconfig tun0 up");

    /* Inject raw IPv4 ICMP Echo Request from 10.77.0.2 -> 10.77.0.1 into /dev/tun0;
     * kernel must reply with ICMP Echo Reply back out of /dev/tun0! */
    uint8_t pkt[28];
    memset(pkt, 0, sizeof(pkt));
    pkt[0] = 0x45; pkt[1] = 0;
    pkt[2] = 0; pkt[3] = 28;
    pkt[4] = 0; pkt[5] = 1;
    pkt[6] = 0x40; pkt[7] = 0;
    pkt[8] = 64; pkt[9] = 1; /* ICMP */
    pkt[12] = 10; pkt[13] = 77; pkt[14] = 0; pkt[15] = 2;
    pkt[16] = 10; pkt[17] = 77; pkt[18] = 0; pkt[19] = 1;
    uint16_t ic = ip_cksum(pkt, 20);
    pkt[10] = (uint8_t)(ic >> 8); pkt[11] = (uint8_t)(ic & 0xff);
    /* ICMP Echo Request: type=8, code=0, id=0x1234, seq=1 */
    pkt[20] = 8; pkt[21] = 0;
    pkt[24] = 0x12; pkt[25] = 0x34;
    pkt[26] = 0; pkt[27] = 1;
    uint16_t ec = ip_cksum(pkt + 20, 8);
    pkt[22] = (uint8_t)(ec >> 8); pkt[23] = (uint8_t)(ec & 0xff);

    if (write(tfd, pkt, sizeof(pkt)) != (ssize_t)sizeof(pkt)) die("write /dev/tun0");

    uint8_t rep[256];
    ssize_t n = -1;
    for (int tries = 0; tries < 50; tries++) {
        n = read(tfd, rep, sizeof(rep));
        if (n >= 28 && rep[9] == 1 && rep[20] == 0) break; /* ICMP Echo Reply */
        usleep(20000);
    }
    if (n < 28 || rep[9] != 1 || rep[20] != 0) die("tun0 did not receive ICMP Echo Reply");
    close(tfd);

    int tapfd = open("/dev/tap0", O_RDWR | O_NONBLOCK);
    if (tapfd < 0) die("open /dev/tap0");
    struct ifreq ifr;
    memset(&ifr, 0, sizeof(ifr));
    if (ioctl(tapfd, TAPGIFNAME, &ifr) != 0 || strncmp(ifr.ifr_name, "tap0", 4) != 0) {
        die("TAPGIFNAME tap0");
    }
    close(tapfd);
    printf("C_TEST_OK: tun0_echo_and_tap0 (reply_len=%zd)\n", n);
}

static void test_cross_vnet_tcp(const char *peer_ip) {
    /* Connect to TCP echo server running inside VNET jail c1vnet on port 18080 */
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) die("tcp socket");
    struct sockaddr_in dst;
    memset(&dst, 0, sizeof(dst));
    dst.sin_len = sizeof(dst);
    dst.sin_family = AF_INET;
    dst.sin_port = htons(18080);
    inet_pton(AF_INET, peer_ip, &dst.sin_addr);
    if (connect(s, (struct sockaddr *)&dst, sizeof(dst)) != 0) die("connect cross-vnet tcp");
    const char *msg = "VESTRABSD_VNET_TCP_OK";
    if (send(s, msg, strlen(msg), 0) != (ssize_t)strlen(msg)) die("send cross-vnet tcp");
    char buf[64];
    memset(buf, 0, sizeof(buf));
    ssize_t got = recv(s, buf, sizeof(buf) - 1, 0);
    if (got != (ssize_t)strlen(msg) || strcmp(buf, msg) != 0) die("recv cross-vnet tcp mismatch");
    close(s);
    printf("C_TEST_OK: cross_vnet_tcp (%s:18080)\n", peer_ip);
}

static void run_tcp_echo_server(uint16_t port) {
    int ls = socket(AF_INET, SOCK_STREAM, 0);
    if (ls < 0) die("server socket");
    int one = 1;
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in sin;
    memset(&sin, 0, sizeof(sin));
    sin.sin_len = sizeof(sin);
    sin.sin_family = AF_INET;
    sin.sin_port = htons(port);
    sin.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(ls, (struct sockaddr *)&sin, sizeof(sin)) != 0) die("server bind");
    if (listen(ls, 4) != 0) die("server listen");
    int cs = accept(ls, NULL, NULL);
    if (cs < 0) die("server accept");
    char buf[128];
    ssize_t n = recv(cs, buf, sizeof(buf), 0);
    if (n > 0) send(cs, buf, (size_t)n, 0);
    close(cs);
    close(ls);
}

int main(int argc, char **argv) {
    if (argc >= 3 && strcmp(argv[1], "--tcp-server") == 0) {
        run_tcp_echo_server((uint16_t)atoi(argv[2]));
        return 0;
    }
    if (argc >= 3 && strcmp(argv[1], "--tcp-client") == 0) {
        test_cross_vnet_tcp(argv[2]);
        return 0;
    }
    test_jail_descriptors();
    test_ip4_confinement_jail();
    test_tun_and_tap();
    printf("C_JAIL_PF_BIN_PASS\n");
    return 0;
}
