/* SPDX-License-Identifier: BSD-2-Clause */
/* Copyright (c) 2026, James R Kane */
/*
 * VestraBSD M6 Performance Benchmark Suite (Charter D12).
 * Runs identically on VestraBSD and Stock FreeBSD GENERIC (interleaved)
 * to measure micro-benchmarks + broad workload on NVMe + e1000e.
 */

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static uint64_t now_ns(void) {
    struct timespec ts = {};
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
}

static void bench_getpid(void) {
    const uint64_t iters = 200000ULL;
    uint64_t t0 = now_ns();
    for (uint64_t i = 0; i < iters; i++) {
        (void)getpid();
    }
    uint64_t dt = now_ns() - t0;
    printf("BENCH getpid_ns %llu\n", (unsigned long long)(dt / iters));
}

static void bench_fork_exit(void) {
    const uint64_t iters = 150ULL;
    uint64_t t0 = now_ns();
    for (uint64_t i = 0; i < iters; i++) {
        pid_t pid = fork();
        if (pid == 0) {
            _exit(0);
        }
        int st = 0;
        (void)waitpid(pid, &st, 0);
    }
    uint64_t dt = now_ns() - t0;
    printf("BENCH fork_exit_us %llu\n", (unsigned long long)((dt / iters) / 1000ULL));
}

static void bench_pipe_bw(void) {
    int fds[2] = { -1, -1 };
    if (pipe(fds) != 0) {
        printf("BENCH pipe_mb_s 0\n");
        return;
    }
    const size_t chunk = 65536U;
    const size_t total = 32U * 1024U * 1024U;
    uint8_t *buf = malloc(chunk);
    memset(buf, 0x5a, chunk);

    uint64_t t0 = now_ns();
    pid_t pid = fork();
    if (pid == 0) {
        close(fds[0]);
        size_t sent = 0U;
        while (sent < total) {
            ssize_t w = write(fds[1], buf, chunk);
            if (w <= 0) {
                break;
            }
            sent += (size_t)w;
        }
        close(fds[1]);
        _exit(0);
    }
    close(fds[1]);
    size_t got = 0U;
    while (got < total) {
        ssize_t r = read(fds[0], buf, chunk);
        if (r <= 0) {
            break;
        }
        got += (size_t)r;
    }
    close(fds[0]);
    int st = 0;
    (void)waitpid(pid, &st, 0);
    uint64_t dt = now_ns() - t0;
    free(buf);
    uint64_t mb_s = (dt > 0ULL) ? (((uint64_t)got * 1000000000ULL) / (1024ULL * 1024ULL)) / dt : 0ULL;
    printf("BENCH pipe_mb_s %llu\n", (unsigned long long)mb_s);
}

static void bench_mmap_fault(void) {
    const size_t npages = 2048U;
    const size_t sz = npages * 4096U;
    uint64_t t0 = now_ns();
    uint8_t *p = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (p != MAP_FAILED) {
        for (size_t i = 0; i < npages; i++) {
            p[i * 4096U] = (uint8_t)i;
        }
        munmap(p, sz);
    }
    uint64_t dt = now_ns() - t0;
    printf("BENCH mmap_fault_ns %llu\n", (unsigned long long)(dt / npages));
}

static void bench_nvme_4k(void) {
    int fd = open("/dev/nda0", O_RDONLY);
    if (fd < 0) {
        fd = open("/dev/nvd0", O_RDONLY);
    }
    if (fd < 0) {
        printf("BENCH nvme_4k_iops 0\n");
        return;
    }
    uint8_t buf[4096];
    const uint64_t iters = 1000ULL;
    uint64_t t0 = now_ns();
    for (uint64_t i = 0; i < iters; i++) {
        if (pread(fd, buf, sizeof(buf), (off_t)((i & 255ULL) * 4096ULL)) != (ssize_t)sizeof(buf)) {
            break;
        }
    }
    uint64_t dt = now_ns() - t0;
    close(fd);
    uint64_t iops = (dt > 0ULL) ? (iters * 1000000000ULL) / dt : 0ULL;
    printf("BENCH nvme_4k_iops %llu\n", (unsigned long long)iops);
}

static void bench_tcp_loopback(void) {
    int lfd = socket(AF_INET, SOCK_STREAM, 0);
    if (lfd < 0) {
        printf("BENCH tcp_lo_mb_s 0\n");
        return;
    }
    int one = 1;
    setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in sa = {
        .sin_family = AF_INET,
        .sin_port = htons(19876),
        .sin_addr.s_addr = htonl(INADDR_LOOPBACK),
    };
    if (bind(lfd, (struct sockaddr *)&sa, sizeof(sa)) != 0 || listen(lfd, 4) != 0) {
        close(lfd);
        printf("BENCH tcp_lo_mb_s 0\n");
        return;
    }

    const size_t chunk = 32768U;
    const size_t total = 8U * 1024U * 1024U;
    uint8_t *buf = malloc(chunk);
    memset(buf, 0x3c, chunk);

    uint64_t t0 = now_ns();
    pid_t pid = fork();
    if (pid == 0) {
        close(lfd);
        int cfd = socket(AF_INET, SOCK_STREAM, 0);
        if (cfd >= 0 && connect(cfd, (struct sockaddr *)&sa, sizeof(sa)) == 0) {
            size_t sent = 0U;
            while (sent < total) {
                ssize_t w = write(cfd, buf, chunk);
                if (w <= 0) {
                    break;
                }
                sent += (size_t)w;
            }
            close(cfd);
        }
        _exit(0);
    }

    int afd = accept(lfd, NULL, NULL);
    size_t got = 0U;
    if (afd >= 0) {
        while (got < total) {
            ssize_t r = read(afd, buf, chunk);
            if (r <= 0) {
                break;
            }
            got += (size_t)r;
        }
        close(afd);
    }
    close(lfd);
    int st = 0;
    (void)waitpid(pid, &st, 0);
    uint64_t dt = now_ns() - t0;
    free(buf);
    uint64_t mb_s = (dt > 0ULL) ? (((uint64_t)got * 1000000000ULL) / (1024ULL * 1024ULL)) / dt : 0ULL;
    printf("BENCH tcp_lo_mb_s %llu\n", (unsigned long long)mb_s);
}

static void bench_broad_workload(void) {
    uint64_t t0 = now_ns();
    int rc = system(
        "rm -rf /tmp/m6b && mkdir -p /tmp/m6b && "
        "i=0; while [ $i -lt 48 ]; do "
        "  dd if=/dev/zero of=/tmp/m6b/f$i bs=4096 count=4 2>/dev/null; "
        "  i=$((i + 1)); "
        "done && "
        "tar -cf /tmp/m6b.tar -C /tmp/m6b . && "
        "cksum /tmp/m6b.tar >/dev/null && "
        "rm -rf /tmp/m6b /tmp/m6b.tar");
    (void)rc;
    uint64_t dt = now_ns() - t0;
    printf("BENCH broad_ms %llu\n", (unsigned long long)(dt / 1000000ULL));
}

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    printf("M6_BENCH_START\n");
    bench_getpid();
    bench_fork_exit();
    bench_pipe_bw();
    bench_mmap_fault();
    bench_nvme_4k();
    bench_tcp_loopback();
    bench_broad_workload();
    printf("M6_BENCH_DONE\n");
    return 0;
}
