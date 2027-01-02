// SPDX-License-Identifier: BSD-2-Clause
// Copyright (c) 2026, James R Kane
//
// Track G5 In-Guest Radeon RDNA2 (Raphael drmn0) & Southern Islands (FirePro
// D700 drmn1) `amdgpu` 3.64.0 UAPI Verification Binary (`rad_job`).

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#define DIE(msg) do { fprintf(stderr, "FAIL rad_job: %s (errno=%d: %s)\n", (msg), errno, strerror(errno)); exit(1); } while (0)
#define CHECK(cond, msg) do { if (!(cond)) { fprintf(stderr, "FAIL rad_job: %s\n", (msg)); exit(1); } } while (0)

// DRM generic structs & ioctls
struct drm_version {
    int32_t major, minor, patchlevel;
    uint32_t pad0;
    uint64_t name_len, name;
    uint64_t date_len, date;
    uint64_t desc_len, desc;
};
struct drm_prime_handle {
    uint32_t handle, flags;
    int32_t fd;
};
struct drm_mode_fb_cmd2 {
    uint32_t fb_id, width, height, pixel_format, flags;
    uint32_t handles[4], pitches[4], offsets[4];
    uint32_t pad0;
    uint64_t modifier[4];
};
struct drm_mode_atomic {
    uint32_t flags, crtc_id, fb_id, src_w, src_h, crtc_w, crtc_h;
    int32_t in_fence_fd, out_fence_fd;
    uint32_t pad;
};
struct drm_syncobj_create { uint32_t handle, flags; };
struct drm_syncobj_destroy { uint32_t handle, pad; };
struct drm_syncobj_handle { uint32_t handle, flags; int32_t fd; uint32_t pad; };
struct drm_syncobj_array { uint64_t handles; uint32_t count_handles, pad; };
struct drm_syncobj_timeline_array { uint64_t handles, points; uint32_t count_handles, flags; };
struct drm_syncobj_timeline_wait {
    uint64_t handles, points;
    int64_t timeout_nsec;
    uint32_t count_handles, flags, first_signaled, pad;
};
struct drm_syncobj_transfer {
    uint32_t src_handle, dst_handle;
    uint64_t src_point, dst_point;
    uint32_t flags, pad;
};
struct sync_merge_data {
    char name[32];
    int32_t fd2, fence;
    uint32_t flags, pad;
};
struct sync_file_info {
    char name[32];
    int32_t status;
    uint32_t flags, num_fences, pad;
    uint64_t sync_fence_info;
};

#define DRM_IOCTL_VERSION            _IOWR('d', 0x00, struct drm_version)
#define DRM_IOCTL_PRIME_HANDLE_TO_FD _IOWR('d', 0x2d, struct drm_prime_handle)
#define DRM_IOCTL_PRIME_FD_TO_HANDLE _IOWR('d', 0x2e, struct drm_prime_handle)
#define DRM_IOCTL_MODE_RMFB          _IOWR('d', 0xaf, uint32_t)
#define DRM_IOCTL_MODE_ADDFB2        _IOWR('d', 0xb8, struct drm_mode_fb_cmd2)
#define DRM_IOCTL_MODE_ATOMIC        _IOWR('d', 0xbc, struct drm_mode_atomic)
#define DRM_IOCTL_SYNCOBJ_CREATE     _IOWR('d', 0xbf, struct drm_syncobj_create)
#define DRM_IOCTL_SYNCOBJ_DESTROY    _IOWR('d', 0xc0, struct drm_syncobj_destroy)
#define DRM_IOCTL_SYNCOBJ_HANDLE_TO_FD _IOWR('d', 0xc1, struct drm_syncobj_handle)
#define DRM_IOCTL_SYNCOBJ_FD_TO_HANDLE _IOWR('d', 0xc2, struct drm_syncobj_handle)
#define DRM_IOCTL_SYNCOBJ_SIGNAL     _IOWR('d', 0xc5, struct drm_syncobj_array)
#define DRM_IOCTL_SYNCOBJ_TIMELINE_WAIT   _IOWR('d', 0xca, struct drm_syncobj_timeline_wait)
#define DRM_IOCTL_SYNCOBJ_QUERY           _IOWR('d', 0xcb, struct drm_syncobj_timeline_array)
#define DRM_IOCTL_SYNCOBJ_TRANSFER        _IOWR('d', 0xcc, struct drm_syncobj_transfer)
#define DRM_IOCTL_SYNCOBJ_TIMELINE_SIGNAL _IOWR('d', 0xcd, struct drm_syncobj_timeline_array)
#define SYNC_IOC_MERGE               _IOWR('>', 0x03, struct sync_merge_data)
#define SYNC_IOC_FILE_INFO           _IOWR('>', 0x04, struct sync_file_info)

// amdgpu 3.64 UAPI structs & ioctls
struct amdgpu_gem_create { uint64_t bo_size, alignment, domains, domain_flags; };
struct amdgpu_gem_mmap { uint64_t handle_or_offset; };
struct amdgpu_ctx { uint32_t op, flags, ctx_id; int32_t priority; };
struct amdgpu_bo_list { uint32_t op, list_handle, bo_number, bo_info_size; uint64_t bo_info_ptr; };
struct amdgpu_bo_list_entry { uint32_t bo_handle, bo_priority; };
struct amdgpu_cs { uint32_t ctx_id, bo_list_handle, num_chunks, flags; uint64_t chunks; };
struct amdgpu_cs_chunk { uint32_t chunk_id, length_dw; uint64_t chunk_data; };
struct amdgpu_cs_chunk_ib { uint32_t _pad, flags; uint64_t va_start; uint32_t ib_bytes, ip_type, ip_instance, ring; };
struct amdgpu_info { uint64_t return_pointer; uint32_t return_size, query, a0, a1, a2, a3; };
struct amdgpu_gem_metadata {
    uint32_t handle, op;
    uint64_t flags, tiling_info;
    uint32_t data_size_bytes;
    uint32_t data[64];
    uint32_t pad;
};
struct amdgpu_gem_va { uint32_t handle, pad, op, flags; uint64_t va_address, offset_in_bo, map_size; };
struct amdgpu_wait_cs { uint64_t handle, timeout; uint32_t ip_type, ip_instance, ring, ctx_id; };
struct amdgpu_fence { uint32_t ctx_id, ip_type, ip_instance, ring; uint64_t seq_no; };
struct amdgpu_wait_fences { uint64_t fences; uint32_t fence_count, wait_all; uint64_t timeout_ns; };
struct amdgpu_fence_to_handle { uint32_t ctx_id, ip_type, ip_instance, ring; uint64_t seq_no; uint32_t what, pad; };

#define DRM_IOCTL_AMDGPU_GEM_CREATE     _IOWR('d', 0x40, struct amdgpu_gem_create)
#define DRM_IOCTL_AMDGPU_GEM_MMAP       _IOWR('d', 0x41, struct amdgpu_gem_mmap)
#define DRM_IOCTL_AMDGPU_CTX            _IOWR('d', 0x42, struct amdgpu_ctx)
#define DRM_IOCTL_AMDGPU_BO_LIST        _IOWR('d', 0x43, struct amdgpu_bo_list)
#define DRM_IOCTL_AMDGPU_CS             _IOWR('d', 0x44, struct amdgpu_cs)
#define DRM_IOCTL_AMDGPU_INFO           _IOW ('d', 0x45, struct amdgpu_info)
#define DRM_IOCTL_AMDGPU_GEM_METADATA   _IOWR('d', 0x46, struct amdgpu_gem_metadata)
#define DRM_IOCTL_AMDGPU_GEM_VA         _IOW ('d', 0x48, struct amdgpu_gem_va)
#define DRM_IOCTL_AMDGPU_WAIT_CS        _IOWR('d', 0x49, struct amdgpu_wait_cs)
#define DRM_IOCTL_AMDGPU_WAIT_FENCES    _IOWR('d', 0x52, struct amdgpu_wait_fences)
#define DRM_IOCTL_AMDGPU_FENCE_TO_HANDLE _IOWR('d', 0x54, struct amdgpu_fence_to_handle)
#define DRM_IOCTL_AMDGPU_USERQ          _IOWR('d', 0x56, uint64_t)

// Helpers to locate amdgpu card nodes dynamically
static int open_amdgpu_unit(int want_unit, char *out_path, size_t out_sz) {
    int found = 0;
    for (int i = 0; i < 8; i++) {
        char path[32];
        snprintf(path, sizeof(path), "/dev/dri/card%d", i);
        int fd = open(path, O_RDWR);
        if (fd < 0) continue;
        char name[32] = {0};
        struct drm_version v = {0};
        v.name_len = sizeof(name) - 1;
        v.name = (uint64_t)(uintptr_t)name;
        if (ioctl(fd, DRM_IOCTL_VERSION, &v) == 0 && strcmp(name, "amdgpu") == 0) {
            if (found == want_unit) {
                if (out_path) snprintf(out_path, out_sz, "%s", path);
                return fd;
            }
            found++;
        }
        close(fd);
    }
    return -1;
}

static uint32_t gem_create(int fd, uint64_t sz, uint64_t domains, uint64_t flags) {
    struct amdgpu_gem_create c = { .bo_size = sz, .alignment = 4096, .domains = domains, .domain_flags = flags };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_GEM_CREATE, &c) != 0) DIE("GEM_CREATE");
    return (uint32_t)(c.bo_size & 0xffffffffu);
}

static void *gem_mmap(int fd, uint32_t h, size_t sz) {
    struct amdgpu_gem_mmap m = { .handle_or_offset = h };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_GEM_MMAP, &m) != 0) DIE("GEM_MMAP");
    void *p = mmap(NULL, sz, PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)m.handle_or_offset);
    if (p == MAP_FAILED) DIE("mmap");
    return p;
}

static void gem_va_map(int fd, uint32_t h, uint64_t va, uint64_t sz) {
    struct amdgpu_gem_va v = { .handle = h, .op = 1, .flags = 7, .va_address = va, .offset_in_bo = 0, .map_size = sz };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_GEM_VA, &v) != 0) DIE("GEM_VA MAP");
}

static uint32_t ctx_alloc(int fd) {
    struct amdgpu_ctx c = { .op = 1 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_CTX, &c) != 0) DIE("CTX ALLOC");
    return c.op; // out.ctx_id at offset 0
}

static uint64_t ctx_query2(int fd, uint32_t ctx_id) {
    struct amdgpu_ctx c = { .op = 4, .ctx_id = ctx_id };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_CTX, &c) != 0) DIE("CTX QUERY2");
    uint64_t bits = 0;
    memcpy(&bits, &c, 8);
    return bits;
}

static int submit_ib(int fd, uint32_t ctx_id, uint32_t ip_type, uint32_t ring, uint64_t ib_va, uint32_t ib_bytes, uint32_t out_syncobj, uint64_t *out_seq) {
    struct amdgpu_cs_chunk_ib ib = { .va_start = ib_va, .ib_bytes = ib_bytes, .ip_type = ip_type, .ip_instance = 0, .ring = ring };
    struct amdgpu_cs_chunk ch[2] = {0};
    uint64_t ptrs[2] = {0};
    ch[0].chunk_id = 1; // IB
    ch[0].length_dw = sizeof(ib) / 4;
    ch[0].chunk_data = (uint64_t)(uintptr_t)&ib;
    ptrs[0] = (uint64_t)(uintptr_t)&ch[0];
    uint32_t nch = 1;
    uint32_t out_h = out_syncobj;
    if (out_syncobj != 0) {
        ch[1].chunk_id = 5; // SYNCOBJ_OUT
        ch[1].length_dw = 1;
        ch[1].chunk_data = (uint64_t)(uintptr_t)&out_h;
        ptrs[1] = (uint64_t)(uintptr_t)&ch[1];
        nch = 2;
    }
    struct amdgpu_cs cs = { .ctx_id = ctx_id, .num_chunks = nch, .chunks = (uint64_t)(uintptr_t)ptrs };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_CS, &cs) != 0) return -1;
    uint64_t seq = 0;
    memcpy(&seq, &cs, 8);
    if (out_seq) *out_seq = seq;
    return 0;
}

// PM4 WRITE_DATA (dst_sel=5 memory, wr_confirm=1)
static uint32_t build_pm4_write32(uint32_t *out, int compute, uint64_t dst_va, uint32_t val) {
    uint32_t sh = compute ? (1u << 1) : 0u;
    out[0] = (3u << 30) | ((4u - 1u) << 16) | (0x37u << 8) | sh;
    out[1] = (5u << 8) | (1u << 20);
    out[2] = (uint32_t)(dst_va & 0xffffffffu);
    out[3] = (uint32_t)(dst_va >> 32);
    out[4] = val;
    return 5 * 4;
}

// PM4 WAIT_REG_MEM (mem_space=1, func=3 EQ) -> hangs when mem != ref
static uint32_t build_pm4_hang(uint32_t *out, uint64_t va, uint32_t ref) {
    out[0] = (3u << 30) | ((6u - 1u) << 16) | (0x3cu << 8);
    out[1] = 3u | (1u << 4);
    out[2] = (uint32_t)(va & 0xffffffffu);
    out[3] = (uint32_t)(va >> 32);
    out[4] = ref;
    out[5] = 0xffffffffu;
    out[6] = 10;
    return 7 * 4;
}

// SDMA 5.2 COPY
static uint32_t build_sdma5_copy(uint32_t *out, uint64_t src_va, uint64_t dst_va, uint32_t bytes) {
    out[0] = 1u; // SDMA_OP_COPY
    out[1] = bytes - 1u;
    out[2] = 0;
    out[3] = (uint32_t)(src_va & 0xffffffffu);
    out[4] = (uint32_t)(src_va >> 32);
    out[5] = (uint32_t)(dst_va & 0xffffffffu);
    out[6] = (uint32_t)(dst_va >> 32);
    return 7 * 4;
}

// SI DMA 1.0 WRITE
static uint32_t build_sidma_write32(uint32_t *out, uint64_t dst_va, uint32_t val) {
    out[0] = (2u << 28) | 1u; // SI_DMA_WRITE, 1 dword
    out[1] = (uint32_t)(dst_va & 0xffffffffu);
    out[2] = (uint32_t)((dst_va >> 32) & 0xffu);
    out[3] = val;
    return 4 * 4;
}

static void test_raphael(void) {
    char path[32] = {0};
    int fd = open_amdgpu_unit(0, path, sizeof(path));
    CHECK(fd >= 0, "open amdgpu unit 0 (Raphael)");

    // 1. VERSION == amdgpu 3.64.0
    char vname[32] = {0};
    struct drm_version ver = { .name_len = sizeof(vname) - 1, .name = (uint64_t)(uintptr_t)vname };
    if (ioctl(fd, DRM_IOCTL_VERSION, &ver) != 0) DIE("VERSION");
    CHECK(strcmp(vname, "amdgpu") == 0 && ver.major == 3 && ver.minor == 64, "version amdgpu 3.64");

    // 2. INFO queries: DEV_INFO, HW_IP_INFO, MEMORY, VRAM_GTT, VBIOS, READ_MMR_REG, SENSOR, VRAM_LOST_COUNTER
    uint8_t dev_info[440] = {0};
    struct amdgpu_info inf = { .return_pointer = (uint64_t)(uintptr_t)dev_info, .return_size = sizeof(dev_info), .query = 0x16 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0) DIE("INFO DEV_INFO");
    uint32_t dev_id = 0; memcpy(&dev_id, dev_info, 4);
    CHECK(dev_id == 0x164e, "Raphael device_id 0x164e");

    uint8_t hw_ip[40] = {0};
    inf = (struct amdgpu_info){ .return_pointer = (uint64_t)(uintptr_t)hw_ip, .return_size = sizeof(hw_ip), .query = 0x02, .a0 = 0 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0) DIE("INFO HW_IP_INFO GFX");

    uint8_t mem_info[96] = {0};
    inf = (struct amdgpu_info){ .return_pointer = (uint64_t)(uintptr_t)mem_info, .return_size = sizeof(mem_info), .query = 0x19 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0) DIE("INFO MEMORY");

    uint8_t vg[24] = {0};
    inf = (struct amdgpu_info){ .return_pointer = (uint64_t)(uintptr_t)vg, .return_size = sizeof(vg), .query = 0x14 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0) DIE("INFO VRAM_GTT");

    uint32_t vb_sz = 0;
    inf = (struct amdgpu_info){ .return_pointer = (uint64_t)(uintptr_t)&vb_sz, .return_size = 4, .query = 0x1b, .a0 = 1 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0) DIE("INFO VBIOS_SIZE");
    CHECK(vb_sz >= 128, "VBIOS size >= 128");

    uint32_t grbm = 0;
    inf = (struct amdgpu_info){ .return_pointer = (uint64_t)(uintptr_t)&grbm, .return_size = 4, .query = 0x15, .a0 = 0x2004, .a1 = 1 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0) DIE("INFO READ_MMR_REG allowed");

    inf.a0 = 0xdeadbeefu;
    CHECK(ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0 && errno == EACCES, "INFO READ_MMR_REG disallowed -> EACCES");

    uint32_t temp = 0;
    inf = (struct amdgpu_info){ .return_pointer = (uint64_t)(uintptr_t)&temp, .return_size = 4, .query = 0x1d, .a0 = 3 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0) DIE("INFO SENSOR");
    CHECK(temp > 0, "SENSOR temp > 0");

    // 3. USERQ -> EOPNOTSUPP
    uint64_t uq = 0;
    CHECK(ioctl(fd, DRM_IOCTL_AMDGPU_USERQ, &uq) != 0 && errno == EOPNOTSUPP, "USERQ -> EOPNOTSUPP");

    // 4. GEM_CREATE, GEM_METADATA (288 B), GEM_MMAP, GEM_VA, BO_LIST, GFX + Compute + SDMA CS
    uint32_t ib_h = gem_create(fd, 4096, 4, 1); // VRAM | CPU_ACCESS_REQUIRED
    uint32_t dst_h = gem_create(fd, 4096, 4, 1);
    uint32_t dst2_h = gem_create(fd, 4096, 4, 1);

    struct amdgpu_gem_metadata md = { .handle = dst_h, .op = 1, .flags = 0x55, .tiling_info = 0x1234, .data_size_bytes = 16 };
    md.data[0] = 0xaa55aa55u;
    if (ioctl(fd, DRM_IOCTL_AMDGPU_GEM_METADATA, &md) != 0) DIE("GEM_METADATA SET");
    struct amdgpu_gem_metadata md2 = { .handle = dst_h, .op = 0 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_GEM_METADATA, &md2) != 0) DIE("GEM_METADATA GET");
    CHECK(md2.tiling_info == 0x1234 && md2.data[0] == 0xaa55aa55u, "GEM_METADATA round-trip");

    uint32_t *ib_map = gem_mmap(fd, ib_h, 4096);
    uint32_t *dst_map = gem_mmap(fd, dst_h, 4096);
    uint32_t *dst2_map = gem_mmap(fd, dst2_h, 4096);
    memset(dst_map, 0, 4096);
    memset(dst2_map, 0, 4096);

    gem_va_map(fd, ib_h, 0x100000ULL, 4096);
    gem_va_map(fd, dst_h, 0x101000ULL, 4096);
    gem_va_map(fd, dst2_h, 0x102000ULL, 4096);

    struct amdgpu_bo_list_entry ble[2] = { { dst_h, 0 }, { dst2_h, 0 } };
    struct amdgpu_bo_list bl = { .op = 0, .bo_number = 2, .bo_info_size = sizeof(ble[0]), .bo_info_ptr = (uint64_t)(uintptr_t)ble };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_BO_LIST, &bl) != 0) DIE("BO_LIST CREATE");
    uint32_t bl_id = bl.op;

    uint32_t ctx = ctx_alloc(fd);
    struct drm_syncobj_create sc = {0};
    if (ioctl(fd, DRM_IOCTL_SYNCOBJ_CREATE, &sc) != 0) DIE("SYNCOBJ_CREATE");

    // GFX CS: write 0xCAFEBABE to dst_map[0]
    uint32_t nb = build_pm4_write32(ib_map, 0, 0x101000ULL, 0xcafebabeu);
    uint64_t seq_gfx = 0;
    CHECK(submit_ib(fd, ctx, 0, 0, 0x100000ULL, nb, sc.handle, &seq_gfx) == 0, "GFX CS");
    struct amdgpu_wait_cs wcs = { .handle = seq_gfx, .timeout = 1000000000ULL, .ip_type = 0, .ring = 0, .ctx_id = ctx };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_WAIT_CS, &wcs) != 0) DIE("WAIT_CS GFX");
    CHECK(dst_map[0] == 0xcafebabeu, "GFX PM4 WRITE_DATA verified");

    // Compute CS: write 0x11223344 to dst_map[1]
    nb = build_pm4_write32(ib_map, 1, 0x101004ULL, 0x11223344u);
    uint64_t seq_comp = 0;
    CHECK(submit_ib(fd, ctx, 1, 0, 0x100000ULL, nb, 0, &seq_comp) == 0, "Compute CS");
    CHECK(dst_map[1] == 0x11223344u, "Compute PM4 WRITE_DATA verified");

    // SDMA CS: copy 8 bytes from dst to dst2
    nb = build_sdma5_copy(ib_map, 0x101000ULL, 0x102000ULL, 8);
    uint64_t seq_sdma = 0;
    CHECK(submit_ib(fd, ctx, 2, 0, 0x100000ULL, nb, 0, &seq_sdma) == 0, "SDMA CS");
    CHECK(dst2_map[0] == 0xcafebabeu && dst2_map[1] == 0x11223344u, "SDMA5 COPY verified");

    // WAIT_FENCES across GFX + SDMA
    struct amdgpu_fence af[2] = {
        { ctx, 0, 0, 0, seq_gfx },
        { ctx, 2, 0, 0, seq_sdma }
    };
    struct amdgpu_wait_fences wf = { .fences = (uint64_t)(uintptr_t)af, .fence_count = 2, .wait_all = 1, .timeout_ns = 1000000000ULL };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_WAIT_FENCES, &wf) != 0) DIE("WAIT_FENCES");

    // 5. amdsync: FENCE_TO_HANDLE -> poll + kqueue -> SYNC_IOC_MERGE + FILE_INFO -> timeline syncobj
    struct amdgpu_fence_to_handle f2h = { .ctx_id = ctx, .ip_type = 0, .ring = 0, .seq_no = seq_gfx, .what = 0 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_FENCE_TO_HANDLE, &f2h) != 0) DIE("FENCE_TO_HANDLE 1");
    int sf1 = (int)f2h.ctx_id;
    f2h = (struct amdgpu_fence_to_handle){ .ctx_id = ctx, .ip_type = 2, .ring = 0, .seq_no = seq_sdma, .what = 0 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_FENCE_TO_HANDLE, &f2h) != 0) DIE("FENCE_TO_HANDLE 2");
    int sf2 = (int)f2h.ctx_id;

    struct pollfd pfd = { .fd = sf1, .events = POLLIN };
    CHECK(poll(&pfd, 1, 100) == 1 && (pfd.revents & POLLIN), "sync_file poll POLLIN");

    int kq = kqueue();
    CHECK(kq >= 0, "kqueue");
    struct kevent kev, out_ev;
    EV_SET(&kev, sf1, EVFILT_READ, EV_ADD | EV_ONESHOT, 0, 0, NULL);
    struct timespec ts = { 0, 100000000 };
    CHECK(kevent(kq, &kev, 1, &out_ev, 1, &ts) == 1, "sync_file kqueue EVFILT_READ");
    close(kq);

    struct sync_merge_data sm = { .fd2 = sf2 };
    snprintf(sm.name, sizeof(sm.name), "rad_merge");
    if (ioctl(sf1, SYNC_IOC_MERGE, &sm) != 0) DIE("SYNC_IOC_MERGE");
    int sf_m = sm.fence;
    struct sync_file_info sfi = {0};
    if (ioctl(sf_m, SYNC_IOC_FILE_INFO, &sfi) != 0) DIE("SYNC_IOC_FILE_INFO");
    CHECK(sfi.num_fences == 2 && sfi.status == 1, "SYNC_IOC_FILE_INFO num_fences==2");
    close(sf1); close(sf2); close(sf_m);

    // Timeline syncobj signal/query/wait/transfer
    struct drm_syncobj_create tl = {0};
    if (ioctl(fd, DRM_IOCTL_SYNCOBJ_CREATE, &tl) != 0) DIE("SYNCOBJ_CREATE tl");
    uint32_t tl_h = tl.handle;
    uint64_t tl_pt = 7;
    struct drm_syncobj_timeline_array tla = { .handles = (uint64_t)(uintptr_t)&tl_h, .points = (uint64_t)(uintptr_t)&tl_pt, .count_handles = 1 };
    if (ioctl(fd, DRM_IOCTL_SYNCOBJ_TIMELINE_SIGNAL, &tla) != 0) DIE("TIMELINE_SIGNAL");
    uint64_t qpt = 0;
    tla.points = (uint64_t)(uintptr_t)&qpt;
    if (ioctl(fd, DRM_IOCTL_SYNCOBJ_QUERY, &tla) != 0) DIE("SYNCOBJ_QUERY");
    CHECK(qpt == 7, "timeline query == 7");
    struct drm_syncobj_timeline_wait tlw = { .handles = (uint64_t)(uintptr_t)&tl_h, .points = (uint64_t)(uintptr_t)&tl_pt, .timeout_nsec = 1000000000LL, .count_handles = 1 };
    if (ioctl(fd, DRM_IOCTL_SYNCOBJ_TIMELINE_WAIT, &tlw) != 0) DIE("TIMELINE_WAIT");

    // 6. 2-FD GPUVM isolation + PRIME export/import + shared syncobj FD
    int fd2 = open(path, O_RDWR);
    CHECK(fd2 >= 0, "open 2nd FD on Raphael");
    uint32_t ib2_h = gem_create(fd2, 4096, 4, 1);
    uint32_t iso_h = gem_create(fd2, 4096, 4, 1);
    uint32_t *ib2_map = gem_mmap(fd2, ib2_h, 4096);
    uint32_t *iso_map = gem_mmap(fd2, iso_h, 4096);
    gem_va_map(fd2, ib2_h, 0x100000ULL, 4096);
    gem_va_map(fd2, iso_h, 0x101000ULL, 4096); // SAME VA as fd1's dst_h!
    uint32_t ctx2 = ctx_alloc(fd2);
    nb = build_pm4_write32(ib2_map, 0, 0x101000ULL, 0x99887766u);
    CHECK(submit_ib(fd2, ctx2, 0, 0, 0x100000ULL, nb, 0, NULL) == 0, "FD2 isolated CS");
    CHECK(iso_map[0] == 0x99887766u && dst_map[0] == 0xcafebabeu, "2-FD GPUVM isolation verified");

    // PRIME share dst_h from fd -> fd2
    struct drm_prime_handle ph = { .handle = dst_h, .flags = O_CLOEXEC };
    if (ioctl(fd, DRM_IOCTL_PRIME_HANDLE_TO_FD, &ph) != 0) DIE("PRIME_HANDLE_TO_FD");
    int prime_fd = ph.fd;
    struct drm_prime_handle ph2 = { .fd = prime_fd };
    if (ioctl(fd2, DRM_IOCTL_PRIME_FD_TO_HANDLE, &ph2) != 0) DIE("PRIME_FD_TO_HANDLE");
    uint32_t *pmap = gem_mmap(fd2, ph2.handle, 4096);
    CHECK(pmap[0] == 0xcafebabeu, "PRIME cross-FD zero-copy verified");
    munmap(pmap, 4096);
    close(prime_fd);
    munmap(ib2_map, 4096); munmap(iso_map, 4096);
    close(fd2);

    // 7. KMS Atomic commit
    uint32_t fb_h = gem_create(fd, 1920 * 4 * 2, 4, 1);
    struct drm_mode_fb_cmd2 fb = { .width = 1920, .height = 2, .pixel_format = 0x34325258u /* XR24 */ };
    fb.handles[0] = fb_h; fb.pitches[0] = 1920 * 4;
    if (ioctl(fd, DRM_IOCTL_MODE_ADDFB2, &fb) != 0) DIE("ADDFB2");
    struct drm_mode_atomic at = { .flags = 0, .crtc_id = 31, .fb_id = fb.fb_id, .src_w = 1920, .src_h = 2, .crtc_w = 1920, .crtc_h = 2, .in_fence_fd = -1, .out_fence_fd = -1 };
    if (ioctl(fd, DRM_IOCTL_MODE_ATOMIC, &at) != 0) DIE("MODE_ATOMIC");
    CHECK(at.out_fence_fd >= 0, "MODE_ATOMIC out_fence_fd");
    close(at.out_fence_fd);
    uint32_t rm_id = fb.fb_id;
    if (ioctl(fd, DRM_IOCTL_MODE_RMFB, &rm_id) != 0) DIE("RMFB");

    // 8. Ring hang recovery: guilty (5), queued innocent (1), ECANCELED, idle survival (0)
    uint32_t ctx_guilty = ctx_alloc(fd);
    uint32_t ctx_inno = ctx_alloc(fd);
    uint32_t ctx_idle = ctx_alloc(fd);

    nb = build_pm4_hang(ib_map, 0x101008ULL, 0x55555555u);
    uint64_t seq_h = 0;
    CHECK(submit_ib(fd, ctx_guilty, 0, 0, 0x100000ULL, nb, 0, &seq_h) == 0, "submit hang IB");
    // Queue innocent context behind guilty on same hung ring
    uint64_t seq_inno = 0;
    CHECK(submit_ib(fd, ctx_inno, 0, 0, 0x100000ULL, nb, 0, &seq_inno) == 0, "submit queued innocent IB");
    // Trigger recovery via WAIT_CS
    wcs = (struct amdgpu_wait_cs){ .handle = seq_h, .timeout = 100000000ULL, .ip_type = 0, .ring = 0, .ctx_id = ctx_guilty };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_WAIT_CS, &wcs) != 0) DIE("WAIT_CS hang recovery");

    CHECK(ctx_query2(fd, ctx_guilty) == 5ULL, "guilty ctx state == 5 (RESET|GUILTY)");
    CHECK(ctx_query2(fd, ctx_inno) == 1ULL, "queued innocent ctx state == 1 (RESET)");
    CHECK(ctx_query2(fd, ctx_idle) == 0ULL, "idle ctx state == 0");

    // Later CS on guilty & innocent must fail ECANCELED
    nb = build_pm4_write32(ib_map, 0, 0x101000ULL, 0x77777777u);
    CHECK(submit_ib(fd, ctx_guilty, 0, 0, 0x100000ULL, nb, 0, NULL) != 0 && errno == ECANCELED, "guilty later CS -> ECANCELED");
    CHECK(submit_ib(fd, ctx_inno, 0, 0, 0x100000ULL, nb, 0, NULL) != 0 && errno == ECANCELED, "innocent later CS -> ECANCELED");
    // Idle context continues cleanly!
    CHECK(submit_ib(fd, ctx_idle, 0, 0, 0x100000ULL, nb, 0, NULL) == 0, "idle ctx survives ring reset");
    CHECK(dst_map[0] == 0x77777777u, "idle ctx post-reset write verified");

    // Cleanup BO list
    bl = (struct amdgpu_bo_list){ .op = 1, .list_handle = bl_id };
    (void)ioctl(fd, DRM_IOCTL_AMDGPU_BO_LIST, &bl);
    munmap(ib_map, 4096); munmap(dst_map, 4096); munmap(dst2_map, 4096);
    close(fd);
    printf("rad_job: raphael PASS\n");
}

static void test_d700(void) {
    int fd = open_amdgpu_unit(1, NULL, 0);
    CHECK(fd >= 0, "open amdgpu unit 1 (FirePro D700)");

    // 1. Verify Tahiti device_id 0x6798
    uint8_t dev_info[440] = {0};
    struct amdgpu_info inf = { .return_pointer = (uint64_t)(uintptr_t)dev_info, .return_size = sizeof(dev_info), .query = 0x16 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0) DIE("D700 INFO DEV_INFO");
    uint32_t dev_id = 0; memcpy(&dev_id, dev_info, 4);
    CHECK(dev_id == 0x6798, "D700 device_id 0x6798");

    // 2. Far VRAM with NO_CPU_ACCESS -> GEM_MMAP must fail EPERM
    uint32_t far_h = gem_create(fd, 4096, 4 /* VRAM */, 2 /* NO_CPU_ACCESS */);
    struct amdgpu_gem_mmap m = { .handle_or_offset = far_h };
    CHECK(ioctl(fd, DRM_IOCTL_AMDGPU_GEM_MMAP, &m) != 0 && errno == EPERM, "D700 far VRAM NO_CPU_ACCESS -> EPERM");

    // 3. SI 2-level GPUVM + SI-DMA ring WRITE
    uint32_t ib_h = gem_create(fd, 4096, 4, 1);
    uint32_t dst_h = gem_create(fd, 4096, 4, 1);
    uint32_t *ib_map = gem_mmap(fd, ib_h, 4096);
    uint32_t *dst_map = gem_mmap(fd, dst_h, 4096);
    dst_map[0] = 0;
    gem_va_map(fd, ib_h, 0x200000ULL, 4096);
    gem_va_map(fd, dst_h, 0x201000ULL, 4096);

    uint32_t ctx = ctx_alloc(fd);
    uint32_t nb = build_sidma_write32(ib_map, 0x201000ULL, 0xdeadf00du);
    CHECK(submit_ib(fd, ctx, 2 /* DMA */, 0, 0x200000ULL, nb, 0, NULL) == 0, "D700 SI-DMA CS");
    CHECK(dst_map[0] == 0xdeadf00du, "D700 SI-DMA WRITE verified");

    munmap(ib_map, 4096); munmap(dst_map, 4096);
    close(fd);
    printf("rad_job: d700 PASS\n");
}

static void check_sensor_sclk(int unit, uint32_t expected_mhz) {
    int fd = open_amdgpu_unit(unit, NULL, 0);
    CHECK(fd >= 0, "open amdgpu for sensor");
    uint32_t sclk = 0;
    struct amdgpu_info inf = { .return_pointer = (uint64_t)(uintptr_t)&sclk, .return_size = 4, .query = 0x1d, .a0 = 1 };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0) DIE("INFO SENSOR SCLK");
    close(fd);
    if (sclk != expected_mhz) {
        fprintf(stderr, "FAIL rad_job: unit %d sclk=%u expected=%u\n", unit, sclk, expected_mhz);
        exit(1);
    }
}

static void check_vram_lost(int unit, uint32_t expected) {
    int fd = open_amdgpu_unit(unit, NULL, 0);
    CHECK(fd >= 0, "open amdgpu for vram_lost");
    uint32_t cnt = 999;
    struct amdgpu_info inf = { .return_pointer = (uint64_t)(uintptr_t)&cnt, .return_size = 4, .query = 0x1f };
    if (ioctl(fd, DRM_IOCTL_AMDGPU_INFO, &inf) != 0) DIE("INFO VRAM_LOST_COUNTER");
    close(fd);
    if (cnt != expected) {
        fprintf(stderr, "FAIL rad_job: unit %d vram_lost=%u expected=%u\n", unit, cnt, expected);
        exit(1);
    }
}

int main(int argc, char **argv) {
    if (argc >= 2 && strcmp(argv[1], "raphael") == 0) {
        test_raphael();
        return 0;
    }
    if (argc >= 2 && strcmp(argv[1], "d700") == 0) {
        test_d700();
        return 0;
    }
    if (argc >= 4 && strcmp(argv[1], "sclk") == 0) {
        check_sensor_sclk(atoi(argv[2]), (uint32_t)atoi(argv[3]));
        return 0;
    }
    if (argc >= 4 && strcmp(argv[1], "vram_lost") == 0) {
        check_vram_lost(atoi(argv[2]), (uint32_t)atoi(argv[3]));
        return 0;
    }
    fprintf(stderr, "usage: rad_job raphael | d700 | sclk <unit> <mhz> | vram_lost <unit> <cnt>\n");
    return 1;
}
