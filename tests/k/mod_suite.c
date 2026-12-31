/* SPDX-License-Identifier: BSD-2-Clause */
/* Copyright (c) 2026, James R Kane */
/*
 * Track K1 End-to-End Loadable Kernel Module Verification Suite (FreeBSD 16 ABI).
 * Runs natively on VestraBSD across amd64, arm64, and riscv64 using stock libc/libthr.
 */

#include <sys/types.h>
#include <sys/param.h>
#include <sys/ioctl.h>
#include <sys/linker.h>
#include <sys/module.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/uio.h>

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define VB_IOCTL_GET_COUNT  _IOR('V', 1, uint32_t)
#define VB_IOCTL_ADD_100    _IOWR('V', 2, uint32_t)
#define VB_IOCTL_DEP_PING   _IOR('V', 3, uint64_t)

static void fail(const char *msg) {
    fprintf(stderr, "MOD_SUITE_FAIL: %s (errno=%d: %s)\n", msg, errno, strerror(errno));
    exit(1);
}

static uint64_t sysctl_u64(const char *name) {
    uint64_t v = 0;
    size_t len = sizeof(v);
    if (sysctlbyname(name, &v, &len, NULL, 0) != 0) {
        fprintf(stderr, "sysctlbyname(%s) failed: %s\n", name, strerror(errno));
        exit(1);
    }
    return v;
}

static uint32_t sysctl_u32(const char *name) {
    uint32_t v = 0;
    size_t len = sizeof(v);
    if (sysctlbyname(name, &v, &len, NULL, 0) != 0) {
        fprintf(stderr, "sysctlbyname(%s) failed: %s\n", name, strerror(errno));
        exit(1);
    }
    return v;
}

struct stress_ctx {
    int fd;
    int is_cdev;
    atomic_int ok_ops;
    atomic_int got_enxio;
    atomic_int bad_err;
    atomic_int stop;
};

static void *stress_worker(void *arg) {
    struct stress_ctx *ctx = (struct stress_ctx *)arg;
    char buf[64];
    const char *msg = "stress-io-tick";
    for (int i = 0; i < 200000 && !atomic_load(&ctx->stop); i++) {
        ssize_t n = pread(ctx->fd, buf, sizeof(buf) - 1, 0);
        if (n < 0) {
            if (errno == ENXIO || errno == EBADF) {
                atomic_fetch_add(&ctx->got_enxio, 1);
                break;
            }
            atomic_store(&ctx->bad_err, errno);
            break;
        }
        if (ctx->is_cdev) {
            uint32_t val = 7;
            if (ioctl(ctx->fd, VB_IOCTL_ADD_100, &val) < 0) {
                if (errno == ENXIO || errno == EBADF) {
                    atomic_fetch_add(&ctx->got_enxio, 1);
                    break;
                }
                atomic_store(&ctx->bad_err, errno);
                break;
            }
            if (val != 107) {
                atomic_store(&ctx->bad_err, EIO);
                break;
            }
        } else {
            ssize_t w = pwrite(ctx->fd, msg, strlen(msg), 0);
            if (w < 0) {
                if (errno == ENXIO || errno == EBADF) {
                    atomic_fetch_add(&ctx->got_enxio, 1);
                    break;
                }
                atomic_store(&ctx->bad_err, errno);
                break;
            }
        }
        atomic_fetch_add(&ctx->ok_ops, 1);
    }
    return NULL;
}

static int do_nmount_vbfs(const char *path) {
    struct iovec iov[4];
    iov[0].iov_base = (void *)"fstype";
    iov[0].iov_len = strlen("fstype") + 1;
    iov[1].iov_base = (void *)"vbfs";
    iov[1].iov_len = strlen("vbfs") + 1;
    iov[2].iov_base = (void *)"fspath";
    iov[2].iov_len = strlen("fspath") + 1;
    iov[3].iov_base = (void *)path;
    iov[3].iov_len = strlen(path) + 1;
    return nmount(iov, 4, 0);
}

int main(void) {
    printf("[1/5] Checking preloaded vb_preload_drv.ko & sysctls...\n");
    char fmods[64] = {0};
    size_t flen = sizeof(fmods);
    if (sysctlbyname("kern.vb.foreign_modules", fmods, &flen, NULL, 0) != 0)
        fail("sysctl kern.vb.foreign_modules");
    if (fmods[0] != '\0')
        fail("kern.vb.foreign_modules must be empty");

    uint32_t preloaded = sysctl_u32("kern.vb.modules.preloaded");
    if (preloaded < 1)
        fail("expected kern.vb.modules.preloaded >= 1");

    int fid_pre = kldfind("vb_preload_drv");
    if (fid_pre < 2)
        fail("kldfind(vb_preload_drv) failed");

    struct kld_file_stat kst;
    memset(&kst, 0, sizeof(kst));
    kst.version = sizeof(kst);
    if (kldstat(fid_pre, &kst) != 0)
        fail("kldstat(vb_preload_drv) failed");
    if (strcmp(kst.name, "vb_preload_drv") != 0 || kst.address == NULL || kst.size == 0)
        fail("kldstat(vb_preload_drv) fields mismatch");

    int fd_pre = open("/dev/vb_preload0", O_RDWR);
    if (fd_pre < 0)
        fail("open(/dev/vb_preload0)");
    char rbuf[64] = {0};
    ssize_t n = pread(fd_pre, rbuf, sizeof(rbuf) - 1, 0);
    if (n <= 0 || strncmp(rbuf, "vb_preload:ok", 13) != 0)
        fail("read(/dev/vb_preload0) initial banner mismatch");
    uint32_t prel_magic = 0;
    if (ioctl(fd_pre, VB_IOCTL_GET_COUNT, &prel_magic) != 0 || prel_magic != 0x5052454cU)
        fail("ioctl(/dev/vb_preload0) magic mismatch");
    if (pwrite(fd_pre, "hello-preload", 13, 0) != 13)
        fail("write(/dev/vb_preload0)");
    memset(rbuf, 0, sizeof(rbuf));
    if (pread(fd_pre, rbuf, sizeof(rbuf) - 1, 0) != 13 || strcmp(rbuf, "hello-preload") != 0)
        fail("readback(/dev/vb_preload0) mismatch");
    close(fd_pre);

    if (kldunload(fid_pre) != 0)
        fail("kldunload(vb_preload_drv)");
    if (kldfind("vb_preload_drv") >= 0)
        fail("vb_preload_drv still present after unload");
    if (open("/dev/vb_preload0", O_RDONLY) >= 0 || errno != ENOENT)
        fail("/dev/vb_preload0 still present after unload");
    if (sysctl_u64("kern.vb.modules.last_unload_ledger_rem") != 0)
        fail("vb_preload_drv unload leaked lease grants");
    printf("  [OK] preloaded vb_preload_drv verified and cleanly unloaded\n");

    printf("[2/5] Checking ABI-hash mismatch rejection (vb_bad_abi.ko)...\n");
    uint64_t rej_before = sysctl_u64("kern.vb.modules.abi_rejections");
    if (kldload("vb_bad_abi") >= 0 || errno != ENOEXEC)
        fail("vb_bad_abi was not rejected with ENOEXEC");
    uint64_t rej_after = sysctl_u64("kern.vb.modules.abi_rejections");
    if (rej_after != rej_before + 1)
        fail("abi_rejections counter did not increment");
    printf("  [OK] vb_bad_abi rejected with ENOEXEC (abi_rejections=%llu)\n",
           (unsigned long long)rej_after);

    printf("[3/5] Checking vb_sample_drv + kldsym + vb_dep_drv + reverse-dep EBUSY...\n");
    int fid_drv = kldload("vb_sample_drv");
    if (fid_drv < 2)
        fail("kldload(vb_sample_drv)");

    struct kld_sym_lookup ksl;
    memset(&ksl, 0, sizeof(ksl));
    ksl.version = sizeof(ksl);
    ksl.symname = "vb_sample_drv_ping";
    if (kldsym(fid_drv, KLDSYM_LOOKUP, &ksl) != 0 || ksl.symvalue == 0)
        fail("kldsym(vb_sample_drv_ping)");

    int fid_dep = kldload("vb_dep_drv");
    if (fid_dep < 2)
        fail("kldload(vb_dep_drv)");

    int fd_dep = open("/dev/vb_dep0", O_RDONLY);
    if (fd_dep < 0)
        fail("open(/dev/vb_dep0)");
    memset(rbuf, 0, sizeof(rbuf));
    if (pread(fd_dep, rbuf, sizeof(rbuf) - 1, 0) <= 0 || strncmp(rbuf, "ping=1042", 9) != 0)
        fail("read(/dev/vb_dep0) cross-module ping mismatch");
    uint64_t live_ping = 0;
    if (ioctl(fd_dep, VB_IOCTL_DEP_PING, &live_ping) != 0 || live_ping != 2042)
        fail("ioctl(/dev/vb_dep0) live cross-module ping mismatch");
    close(fd_dep);

    /* Reverse-dependency EBUSY check */
    if (kldunload(fid_drv) == 0 || errno != EBUSY)
        fail("kldunload(vb_sample_drv) must fail with EBUSY while vb_dep_drv is loaded");

    if (kldunload(fid_dep) != 0)
        fail("kldunload(vb_dep_drv)");
    if (sysctl_u64("kern.vb.modules.last_unload_ledger_rem") != 0)
        fail("vb_dep_drv unload leaked lease grants");
    printf("  [OK] kldsym + cross-module call (1042/2042) + reverse-dep EBUSY verified\n");

    printf("[4/5] Unloading vb_sample_drv under active 4-thread /dev/vb_kmod0 load...\n");
    int fd_drv = open("/dev/vb_kmod0", O_RDWR);
    if (fd_drv < 0)
        fail("open(/dev/vb_kmod0)");
    struct stress_ctx sctx;
    memset(&sctx, 0, sizeof(sctx));
    sctx.fd = fd_drv;
    sctx.is_cdev = 1;

    pthread_t th[4];
    for (int i = 0; i < 4; i++) {
        if (pthread_create(&th[i], NULL, stress_worker, &sctx) != 0)
            fail("pthread_create cdev stress");
    }
    while (atomic_load(&sctx.ok_ops) < 40) {
        usleep(5000);
    }
    if (kldunload(fid_drv) != 0)
        fail("kldunload(vb_sample_drv) under active load");
    for (int i = 0; i < 4; i++) {
        pthread_join(th[i], NULL);
    }
    close(fd_drv);
    if (atomic_load(&sctx.bad_err) != 0)
        fail("cdev stress thread observed unexpected error");
    if (atomic_load(&sctx.got_enxio) < 4)
        fail("not all 4 cdev stress threads received ENXIO on unload");
    if (sysctl_u64("kern.vb.modules.last_unload_ledger_rem") != 0)
        fail("vb_sample_drv stress unload leaked lease grants");

    /* Reload & clean unload */
    fid_drv = kldload("vb_sample_drv");
    if (fid_drv < 2)
        fail("reload kldload(vb_sample_drv)");
    fd_drv = open("/dev/vb_kmod0", O_RDWR);
    if (fd_drv < 0)
        fail("re-open(/dev/vb_kmod0)");
    uint32_t v = 5;
    if (ioctl(fd_drv, VB_IOCTL_ADD_100, &v) != 0 || v != 105)
        fail("reload ioctl(/dev/vb_kmod0)");
    close(fd_drv);
    if (kldunload(fid_drv) != 0)
        fail("reload kldunload(vb_sample_drv)");
    printf("  [OK] 4-thread driver unload stress (%d ops -> 4/4 ENXIO, ledger_rem=0) + reload\n",
           atomic_load(&sctx.ok_ops));

    printf("[5/5] Checking vb_sample_fs (vbfs): mount, I/O, EBUSY, forced kldunload -f under 4-thread load...\n");
    int fid_fs = kldload("vb_sample_fs");
    if (fid_fs < 2)
        fail("kldload(vb_sample_fs)");
    mkdir("/mnt", 0755);
    mkdir("/mnt/vbfs", 0755);
    if (do_nmount_vbfs("/mnt/vbfs") != 0)
        fail("nmount(vbfs, /mnt/vbfs)");

    int fd_f = open("/mnt/vbfs/hello.txt", O_CREAT | O_RDWR, 0644);
    if (fd_f < 0)
        fail("open(/mnt/vbfs/hello.txt)");
    if (pwrite(fd_f, "vbfs-payload-42", 15, 0) != 15)
        fail("write(/mnt/vbfs/hello.txt)");
    memset(rbuf, 0, sizeof(rbuf));
    if (pread(fd_f, rbuf, sizeof(rbuf) - 1, 0) != 15 || strcmp(rbuf, "vbfs-payload-42") != 0)
        fail("read(/mnt/vbfs/hello.txt) mismatch");

    struct stat fst;
    if (fstat(fd_f, &fst) != 0 || fst.st_size != 15)
        fail("fstat(/mnt/vbfs/hello.txt) size mismatch");

    struct statfs sfs;
    if (statfs("/mnt/vbfs", &sfs) != 0 || strcmp(sfs.f_fstypename, "vbfs") != 0)
        fail("statfs(/mnt/vbfs) fstypename mismatch");

    DIR *d = opendir("/mnt/vbfs");
    if (!d)
        fail("opendir(/mnt/vbfs)");
    int found_hello = 0;
    struct dirent *de;
    while ((de = readdir(d)) != NULL) {
        if (strcmp(de->d_name, "hello.txt") == 0) found_hello = 1;
    }
    closedir(d);
    if (!found_hello)
        fail("readdir(/mnt/vbfs) missing hello.txt");

    /* Normal unload while mounted must fail with EBUSY */
    if (kldunload(fid_fs) == 0 || errno != EBUSY)
        fail("kldunload(vb_sample_fs) must fail with EBUSY while mounted");

    /* Forced unload (`kldunloadf(..., LINKER_UNLOAD_FORCE)`) under active 4-thread I/O load */
    memset(&sctx, 0, sizeof(sctx));
    sctx.fd = fd_f;
    sctx.is_cdev = 0;
    for (int i = 0; i < 4; i++) {
        if (pthread_create(&th[i], NULL, stress_worker, &sctx) != 0)
            fail("pthread_create fs stress");
    }
    while (atomic_load(&sctx.ok_ops) < 40) {
        usleep(5000);
    }
    if (kldunloadf(fid_fs, LINKER_UNLOAD_FORCE) != 0)
        fail("kldunloadf(vb_sample_fs, LINKER_UNLOAD_FORCE)");
    for (int i = 0; i < 4; i++) {
        pthread_join(th[i], NULL);
    }
    close(fd_f);
    if (atomic_load(&sctx.bad_err) != 0)
        fail("fs stress thread observed unexpected error");
    if (atomic_load(&sctx.got_enxio) < 4)
        fail("not all 4 fs stress threads received ENXIO on forced unload");
    if (sysctl_u64("kern.vb.modules.last_unload_ledger_rem") != 0)
        fail("vb_sample_fs forced unload leaked lease grants");

    /* Reload, remount, unlink, clean unmount, clean unload */
    fid_fs = kldload("vb_sample_fs");
    if (fid_fs < 2)
        fail("reload kldload(vb_sample_fs)");
    if (do_nmount_vbfs("/mnt/vbfs") != 0)
        fail("remount(vbfs, /mnt/vbfs)");
    fd_f = open("/mnt/vbfs/reloaded.txt", O_CREAT | O_RDWR, 0644);
    if (fd_f < 0 || pwrite(fd_f, "ok", 2, 0) != 2)
        fail("reloaded vbfs create/write");
    close(fd_f);
    if (unlink("/mnt/vbfs/reloaded.txt") != 0)
        fail("reloaded vbfs unlink");
    if (unmount("/mnt/vbfs", 0) != 0)
        fail("unmount(/mnt/vbfs)");
    if (kldunload(fid_fs) != 0)
        fail("final kldunload(vb_sample_fs)");
    if (sysctl_u64("kern.vb.modules.last_unload_ledger_rem") != 0)
        fail("final vb_sample_fs unload leaked lease grants");

    printf("  [OK] 4-thread FS forced unload stress (%d ops -> 4/4 ENXIO, ledger_rem=0) + reload/umount\n",
           atomic_load(&sctx.ok_ops));
    printf("VB_MOD_SUITE_PASS\n");
    return 0;
}
