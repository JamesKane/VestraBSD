// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026, James R Kane
//
// Track G6 In-Guest Qualcomm Adreno 690 (`msm` v1.13.0) & SC8280XP MDSS v8.1
// Verification Binary (`adren_job`).

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#define DIE(msg) do { fprintf(stderr, "FAIL adren_job: %s (errno=%d: %s)\n", (msg), errno, strerror(errno)); exit(1); } while (0)
#define CHECK(cond, msg) do { if (!(cond)) { fprintf(stderr, "FAIL adren_job: %s\n", (msg)); exit(1); } } while (0)

struct drm_version {
    int32_t major, minor, patchlevel;
    uint32_t pad0;
    uint64_t name_len, name, date_len, date, desc_len, desc;
};
struct drm_prime_handle { uint32_t handle, flags; int32_t fd; };
struct drm_mode_fb_cmd2 {
    uint32_t fb_id, width, height, pixel_format, flags;
    uint32_t handles[4], pitches[4], offsets[4], pad0;
    uint64_t modifier[4];
};
struct drm_mode_atomic {
    uint32_t flags, crtc_id, fb_id, src_w, src_h, crtc_w, crtc_h;
    int32_t in_fence_fd, out_fence_fd;
    uint32_t pad;
};
struct drm_syncobj_create { uint32_t handle, flags; };
struct drm_syncobj_timeline_array { uint64_t handles, points; uint32_t count_handles, flags; };

#define DRM_IOCTL_VERSION            _IOWR('d', 0x00, struct drm_version)
#define DRM_IOCTL_PRIME_HANDLE_TO_FD _IOWR('d', 0x2d, struct drm_prime_handle)
#define DRM_IOCTL_PRIME_FD_TO_HANDLE _IOWR('d', 0x2e, struct drm_prime_handle)
#define DRM_IOCTL_MODE_RMFB          _IOWR('d', 0xaf, uint32_t)
#define DRM_IOCTL_MODE_ADDFB2        _IOWR('d', 0xb8, struct drm_mode_fb_cmd2)
#define DRM_IOCTL_MODE_ATOMIC        _IOWR('d', 0xbc, struct drm_mode_atomic)
#define DRM_IOCTL_SYNCOBJ_CREATE     _IOWR('d', 0xbf, struct drm_syncobj_create)
#define DRM_IOCTL_SYNCOBJ_QUERY      _IOWR('d', 0xcb, struct drm_syncobj_timeline_array)

// msm v1.13.0 structs & ioctls
struct msm_param { uint32_t pipe, param; uint64_t value; uint32_t len, pad; };
struct msm_gem_new { uint64_t size; uint32_t flags, handle; };
struct msm_gem_info { uint32_t handle, info; uint64_t value; uint32_t len, pad; };
struct msm_gem_cpu_prep { uint32_t handle, op; int64_t tv_sec, tv_nsec; };
struct msm_gem_cpu_fini { uint32_t handle; };
struct msm_gem_madvise { uint32_t handle, madv, retained; };
struct msm_gem_submit_bo { uint32_t flags, handle; uint64_t presumed; };
struct msm_gem_submit_cmd { uint32_t type, submit_idx, submit_offset, size, pad, nr_relocs; uint64_t relocs; };
struct msm_gem_submit_syncobj { uint32_t handle, flags; uint64_t point; };
struct msm_gem_submit {
    uint32_t flags, fence, nr_bos, nr_cmds;
    uint64_t bos, cmds;
    int32_t fence_fd;
    uint32_t queueid;
    uint64_t in_syncobjs, out_syncobjs;
    uint32_t nr_in_syncobjs, nr_out_syncobjs, syncobj_stride, pad;
};
struct msm_wait_fence { uint32_t fence, pad; int64_t tv_sec, tv_nsec; uint32_t queueid, pad2; };
struct msm_submitqueue { uint32_t flags, prio, id; };
struct msm_submitqueue_query { uint64_t data; uint32_t id, param, len, pad; };
struct msm_vm_bind { uint32_t op, handle; uint64_t va, offset, size; uint32_t flags, pad; };

#define DRM_IOCTL_MSM_GET_PARAM         _IOWR('d', 0x40, struct msm_param)
#define DRM_IOCTL_MSM_SET_PARAM         _IOW ('d', 0x41, struct msm_param)
#define DRM_IOCTL_MSM_GEM_NEW           _IOWR('d', 0x42, struct msm_gem_new)
#define DRM_IOCTL_MSM_GEM_INFO          _IOWR('d', 0x43, struct msm_gem_info)
#define DRM_IOCTL_MSM_GEM_CPU_PREP      _IOW ('d', 0x44, struct msm_gem_cpu_prep)
#define DRM_IOCTL_MSM_GEM_CPU_FINI      _IOW ('d', 0x45, struct msm_gem_cpu_fini)
#define DRM_IOCTL_MSM_GEM_SUBMIT        _IOWR('d', 0x46, struct msm_gem_submit)
#define DRM_IOCTL_MSM_WAIT_FENCE        _IOW ('d', 0x47, struct msm_wait_fence)
#define DRM_IOCTL_MSM_GEM_MADVISE       _IOWR('d', 0x48, struct msm_gem_madvise)
#define DRM_IOCTL_MSM_SUBMITQUEUE_NEW   _IOWR('d', 0x4a, struct msm_submitqueue)
#define DRM_IOCTL_MSM_SUBMITQUEUE_CLOSE _IOW ('d', 0x4b, uint32_t)
#define DRM_IOCTL_MSM_SUBMITQUEUE_QUERY _IOWR('d', 0x4c, struct msm_submitqueue_query)
#define DRM_IOCTL_MSM_VM_BIND           _IOW ('d', 0x4d, struct msm_vm_bind)

static uint32_t odd_parity(uint32_t v) {
    uint32_t ones = 0;
    while (v) { ones += (v & 1u); v >>= 1; }
    return (ones + 1u) & 1u;
}
static uint32_t pm4_pkt7(uint8_t op, uint16_t cnt) {
    uint32_t o = op & 0x7fu, c = cnt & 0x7fffu;
    return 0x70000000u | (odd_parity(o) << 23) | (o << 16) | (odd_parity(c) << 15) | c;
}
static uint32_t build_mem_write(uint32_t *out, uint64_t va, uint32_t val) {
    out[0] = pm4_pkt7(0x3du, 3);
    out[1] = (uint32_t)(va & 0xffffffffu);
    out[2] = (uint32_t)(va >> 32);
    out[3] = val;
    return 4 * 4;
}
static uint32_t build_wait_hang(uint32_t *out, uint64_t va, uint32_t ref) {
    out[0] = pm4_pkt7(0x3cu, 6);
    out[1] = 3u | (1u << 4);
    out[2] = (uint32_t)(va & 0xffffffffu);
    out[3] = (uint32_t)(va >> 32);
    out[4] = ref;
    out[5] = 0xffffffffu;
    out[6] = 10;
    return 7 * 4;
}

static int open_msm(char *out_path, size_t out_sz) {
    for (int i = 0; i < 8; i++) {
        char path[32];
        snprintf(path, sizeof(path), "/dev/dri/card%d", i);
        int fd = open(path, O_RDWR);
        if (fd < 0) continue;
        char name[32] = {0};
        struct drm_version v = { .name_len = sizeof(name) - 1, .name = (uint64_t)(uintptr_t)name };
        if (ioctl(fd, DRM_IOCTL_VERSION, &v) == 0 && strcmp(name, "msm") == 0) {
            if (out_path) snprintf(out_path, out_sz, "%s", path);
            return fd;
        }
        close(fd);
    }
    return -1;
}

static uint32_t gem_new(int fd, uint64_t sz, uint32_t flags) {
    struct msm_gem_new n = { .size = sz, .flags = flags };
    if (ioctl(fd, DRM_IOCTL_MSM_GEM_NEW, &n) != 0) DIE("GEM_NEW");
    return n.handle;
}

static void *gem_mmap(int fd, uint32_t h, size_t sz) {
    struct msm_gem_info gi = { .handle = h, .info = 0 /* GET_OFFSET */ };
    if (ioctl(fd, DRM_IOCTL_MSM_GEM_INFO, &gi) != 0) DIE("GEM_INFO GET_OFFSET");
    void *p = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)gi.value);
    if (p == MAP_FAILED) DIE("mmap");
    return p;
}

static uint64_t get_param(int fd, uint32_t param) {
    struct msm_param p = { .pipe = 0x10, .param = param };
    if (ioctl(fd, DRM_IOCTL_MSM_GET_PARAM, &p) != 0) DIE("GET_PARAM");
    return p.value;
}

int main(void) {
    char path[32] = {0};
    int fd = open_msm(path, sizeof(path));
    CHECK(fd >= 0, "open msm card");

    // 1. VERSION == msm 1.13.0
    char vname[32] = {0};
    struct drm_version ver = { .name_len = sizeof(vname) - 1, .name = (uint64_t)(uintptr_t)vname };
    if (ioctl(fd, DRM_IOCTL_VERSION, &ver) != 0) DIE("VERSION");
    CHECK(strcmp(vname, "msm") == 0 && ver.major == 1 && ver.minor == 13, "version msm 1.13");

    // 2. GET_PARAM & SET_PARAM
    CHECK(get_param(fd, 0x03) == 0x0000ffff06090000ULL, "CHIP_ID == Adreno 690");
    CHECK(get_param(fd, 0x02) == 4 * 1024 * 1024ULL, "GMEM_SIZE == 4 MiB");
    CHECK(get_param(fd, 0x04) == 690000000ULL, "MAX_FREQ == 690 MHz");
    CHECK(get_param(fd, 0x10) == 16ULL, "HBB == 16");
    CHECK(get_param(fd, 0x12) == 6ULL, "UBWC_SWIZZLE == 6");
    CHECK(get_param(fd, 0x16) == 1ULL, "EN_VM_BIND == 1");
    struct msm_param sp = { .pipe = 0x10, .param = 0x0b /* SYSPROF */, .value = 1 };
    if (ioctl(fd, DRM_IOCTL_MSM_SET_PARAM, &sp) != 0) DIE("SET_PARAM SYSPROF");
    CHECK(get_param(fd, 0x0b) == 1ULL, "SYSPROF round-trip");

    // 3. GEM_NEW, GEM_INFO (NAME, IOVA), CPU_PREP/FINI, MADVISE, VM_BIND
    uint32_t ib_h = gem_new(fd, 4096, 0x20000 /* WC */);
    uint32_t dst_h = gem_new(fd, 4096, 0x20000);
    const char *nm = "a690_dst";
    struct msm_gem_info gi = { .handle = dst_h, .info = 2 /* SET_NAME */, .value = (uint64_t)(uintptr_t)nm, .len = 8 };
    if (ioctl(fd, DRM_IOCTL_MSM_GEM_INFO, &gi) != 0) DIE("SET_NAME");
    char nm_out[16] = {0};
    gi = (struct msm_gem_info){ .handle = dst_h, .info = 3 /* GET_NAME */, .value = (uint64_t)(uintptr_t)nm_out, .len = sizeof(nm_out) };
    if (ioctl(fd, DRM_IOCTL_MSM_GEM_INFO, &gi) != 0) DIE("GET_NAME");
    CHECK(strcmp(nm_out, "a690_dst") == 0, "GEM_INFO NAME round-trip");

    struct msm_gem_cpu_prep cp = { .handle = dst_h, .op = 3 };
    if (ioctl(fd, DRM_IOCTL_MSM_GEM_CPU_PREP, &cp) != 0) DIE("CPU_PREP");
    struct msm_gem_cpu_fini cf = { .handle = dst_h };
    if (ioctl(fd, DRM_IOCTL_MSM_GEM_CPU_FINI, &cf) != 0) DIE("CPU_FINI");
    struct msm_gem_madvise mv = { .handle = dst_h, .madv = 0 };
    if (ioctl(fd, DRM_IOCTL_MSM_GEM_MADVISE, &mv) != 0 || mv.retained != 1) DIE("MADVISE");

    uint32_t *ib_map = gem_mmap(fd, ib_h, 4096);
    uint32_t *dst_map = gem_mmap(fd, dst_h, 4096);
    memset(dst_map, 0, 4096);

    // Explicit VM_BIND on 48-bit SMMU CB0
    struct msm_vm_bind vb = { .op = 1, .handle = ib_h, .va = 0x100000000ULL, .offset = 0, .size = 4096 };
    if (ioctl(fd, DRM_IOCTL_MSM_VM_BIND, &vb) != 0) DIE("VM_BIND ib");
    vb = (struct msm_vm_bind){ .op = 1, .handle = dst_h, .va = 0x100010000ULL, .offset = 0, .size = 4096 };
    if (ioctl(fd, DRM_IOCTL_MSM_VM_BIND, &vb) != 0) DIE("VM_BIND dst");

    // 4. SUBMITQUEUE_NEW + GEM_SUBMIT (CP_MEM_WRITE + sync_file + timeline syncobj) + WAIT_FENCE
    struct msm_submitqueue sq = { .prio = 0 };
    if (ioctl(fd, DRM_IOCTL_MSM_SUBMITQUEUE_NEW, &sq) != 0) DIE("SUBMITQUEUE_NEW");
    uint32_t qid = sq.id;

    struct drm_syncobj_create sc = {0};
    if (ioctl(fd, DRM_IOCTL_SYNCOBJ_CREATE, &sc) != 0) DIE("SYNCOBJ_CREATE");

    uint32_t nb = build_mem_write(ib_map, 0x100010000ULL, 0xa690cafeu);
    struct msm_gem_submit_bo bos[2] = { { 1, ib_h, 0 }, { 2, dst_h, 0 } };
    struct msm_gem_submit_cmd cmd = { .type = 1, .submit_idx = 0, .submit_offset = 0, .size = nb, .nr_relocs = 0 };
    struct msm_gem_submit_syncobj out_so = { .handle = sc.handle, .flags = 0, .point = 5 };
    struct msm_gem_submit sub = {
        .flags = 0x20000000u | 0x04000000u, /* FENCE_FD_OUT | SYNCOBJ_OUT */
        .nr_bos = 2, .nr_cmds = 1,
        .bos = (uint64_t)(uintptr_t)bos, .cmds = (uint64_t)(uintptr_t)&cmd,
        .fence_fd = -1, .queueid = qid,
        .out_syncobjs = (uint64_t)(uintptr_t)&out_so, .nr_out_syncobjs = 1, .syncobj_stride = sizeof(out_so)
    };
    if (ioctl(fd, DRM_IOCTL_MSM_GEM_SUBMIT, &sub) != 0) DIE("GEM_SUBMIT");
    CHECK(dst_map[0] == 0xa690cafeu, "A690 PM4 CP_MEM_WRITE verified");
    CHECK(sub.fence_fd >= 0, "GEM_SUBMIT out fence_fd");
    struct pollfd pfd = { .fd = sub.fence_fd, .events = POLLIN };
    CHECK(poll(&pfd, 1, 100) == 1 && (pfd.revents & POLLIN), "out fence_fd POLLIN");
    close(sub.fence_fd);

    uint64_t qpt = 0;
    struct drm_syncobj_timeline_array tla = { .handles = (uint64_t)(uintptr_t)&sc.handle, .points = (uint64_t)(uintptr_t)&qpt, .count_handles = 1 };
    if (ioctl(fd, DRM_IOCTL_SYNCOBJ_QUERY, &tla) != 0) DIE("SYNCOBJ_QUERY");
    CHECK(qpt == 5, "timeline syncobj out point == 5");

    struct msm_wait_fence wf = { .fence = sub.fence, .tv_sec = 1, .queueid = qid };
    if (ioctl(fd, DRM_IOCTL_MSM_WAIT_FENCE, &wf) != 0) DIE("WAIT_FENCE");

    // 5. Relocations forbidden on A690 -> EINVAL
    cmd.nr_relocs = 1;
    sub.flags = 0; sub.nr_out_syncobjs = 0;
    CHECK(ioctl(fd, DRM_IOCTL_MSM_GEM_SUBMIT, &sub) != 0 && errno == EINVAL, "relocs forbidden -> EINVAL");
    cmd.nr_relocs = 0;

    // 6. 2-FD SMMU CB0 VA isolation + PRIME zero-copy
    int fd2 = open(path, O_RDWR);
    CHECK(fd2 >= 0, "open 2nd msm FD");
    uint32_t ib2_h = gem_new(fd2, 4096, 0x20000);
    uint32_t iso_h = gem_new(fd2, 4096, 0x20000);
    uint32_t *ib2_map = gem_mmap(fd2, ib2_h, 4096);
    uint32_t *iso_map = gem_mmap(fd2, iso_h, 4096);
    vb = (struct msm_vm_bind){ .op = 1, .handle = ib2_h, .va = 0x100000000ULL, .size = 4096 };
    if (ioctl(fd2, DRM_IOCTL_MSM_VM_BIND, &vb) != 0) DIE("FD2 VM_BIND ib");
    vb = (struct msm_vm_bind){ .op = 1, .handle = iso_h, .va = 0x100010000ULL, .size = 4096 };
    if (ioctl(fd2, DRM_IOCTL_MSM_VM_BIND, &vb) != 0) DIE("FD2 VM_BIND iso");
    struct msm_submitqueue sq2 = { .prio = 0 };
    if (ioctl(fd2, DRM_IOCTL_MSM_SUBMITQUEUE_NEW, &sq2) != 0) DIE("FD2 queue");
    nb = build_mem_write(ib2_map, 0x100010000ULL, 0x12345678u);
    struct msm_gem_submit_bo bos2[2] = { { 1, ib2_h, 0 }, { 2, iso_h, 0 } };
    cmd.size = nb;
    struct msm_gem_submit sub2 = { .nr_bos = 2, .nr_cmds = 1, .bos = (uint64_t)(uintptr_t)bos2, .cmds = (uint64_t)(uintptr_t)&cmd, .queueid = sq2.id };
    if (ioctl(fd2, DRM_IOCTL_MSM_GEM_SUBMIT, &sub2) != 0) DIE("FD2 submit");
    CHECK(iso_map[0] == 0x12345678u && dst_map[0] == 0xa690cafeu, "2-FD SMMU CB0 isolation verified");

    struct drm_prime_handle ph = { .handle = dst_h, .flags = O_CLOEXEC };
    if (ioctl(fd, DRM_IOCTL_PRIME_HANDLE_TO_FD, &ph) != 0) DIE("PRIME export");
    struct drm_prime_handle ph2 = { .fd = ph.fd };
    if (ioctl(fd2, DRM_IOCTL_PRIME_FD_TO_HANDLE, &ph2) != 0) DIE("PRIME import");
    uint32_t *pmap = gem_mmap(fd2, ph2.handle, 4096);
    CHECK(pmap[0] == 0xa690cafeu, "PRIME zero-copy verified");
    munmap(pmap, 4096); close(ph.fd);
    munmap(ib2_map, 4096); munmap(iso_map, 4096); close(fd2);

    // 7. KMS atomic flip on MDSS v8.1
    uint32_t fb_h = gem_new(fd, 1920 * 4 * 2, 1 /* SCANOUT */);
    struct drm_mode_fb_cmd2 fb = { .width = 1920, .height = 2, .pixel_format = 0x34325258u };
    fb.handles[0] = fb_h; fb.pitches[0] = 1920 * 4;
    if (ioctl(fd, DRM_IOCTL_MODE_ADDFB2, &fb) != 0) DIE("ADDFB2");
    struct drm_mode_atomic at = { .crtc_id = 31, .fb_id = fb.fb_id, .src_w = 1920, .src_h = 2, .crtc_w = 1920, .crtc_h = 2, .in_fence_fd = -1, .out_fence_fd = -1 };
    if (ioctl(fd, DRM_IOCTL_MODE_ATOMIC, &at) != 0) DIE("MODE_ATOMIC");
    CHECK(at.out_fence_fd >= 0, "MDSS atomic out_fence_fd");
    close(at.out_fence_fd);
    uint32_t rmf = fb.fb_id;
    if (ioctl(fd, DRM_IOCTL_MODE_RMFB, &rmf) != 0) DIE("RMFB");

    // 8. Hang recovery -> WAIT_FENCE ECANCELED + SUBMITQUEUE_QUERY faults == 1 + post-recovery submit
    nb = build_wait_hang(ib_map, 0x100010004ULL, 0x55555555u);
    cmd.size = nb;
    sub = (struct msm_gem_submit){ .nr_bos = 2, .nr_cmds = 1, .bos = (uint64_t)(uintptr_t)bos, .cmds = (uint64_t)(uintptr_t)&cmd, .queueid = qid };
    if (ioctl(fd, DRM_IOCTL_MSM_GEM_SUBMIT, &sub) != 0) DIE("hang submit");
    wf = (struct msm_wait_fence){ .fence = sub.fence, .tv_sec = 1, .queueid = qid };
    CHECK(ioctl(fd, DRM_IOCTL_MSM_WAIT_FENCE, &wf) != 0 && errno == ECANCELED, "hang WAIT_FENCE -> ECANCELED");

    uint32_t qfaults = 0;
    struct msm_submitqueue_query qq = { .data = (uint64_t)(uintptr_t)&qfaults, .id = qid, .param = 0, .len = 4 };
    if (ioctl(fd, DRM_IOCTL_MSM_SUBMITQUEUE_QUERY, &qq) != 0) DIE("SUBMITQUEUE_QUERY");
    CHECK(qfaults == 1, "queue faults == 1 after hang");

    // Post-recovery submit succeeds!
    nb = build_mem_write(ib_map, 0x100010000ULL, 0x00a69001u);
    cmd.size = nb;
    if (ioctl(fd, DRM_IOCTL_MSM_GEM_SUBMIT, &sub) != 0) DIE("post-recovery submit");
    CHECK(dst_map[0] == 0x00a69001u, "post-recovery CP_MEM_WRITE verified");

    if (ioctl(fd, DRM_IOCTL_MSM_SUBMITQUEUE_CLOSE, &qid) != 0) DIE("SUBMITQUEUE_CLOSE");
    munmap(ib_map, 4096); munmap(dst_map, 4096);
    close(fd);
    printf("adren_job: PASS\n");
    return 0;
}
