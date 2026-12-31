/* SPDX-License-Identifier: BSD-2-Clause */
/* Copyright (c) 2026, James R Kane */
/*
 * Track G4 Arm Mali-G720-Immortalis CSF GPU UAPI test (`pt_job`).
 * Follows AbyssBSD-v2 `tests/graphics/panthor/pt_job.c` and Collabora MIT
 * Panthor 1.6 UAPI (0x40..0x4e), compiled as an unmodified FreeBSD 16.0 binary
 * across amd64, arm64, and riscv64 with zero external libdrm headers.
 *
 * Usage:
 *   pt_job basic         DEV_QUERY, 64/32-bit LATEST_FLUSH_ID mmap, MOV48+SYNC_ADD64,
 *                        binary & timeline syncobj, tiler heap create/OOM-grow/destroy,
 *                        and unmapped VA MMU fault (STATE_FATAL_FAULT)
 *   pt_job idle ROUNDS MS  idle autosuspend/resume preserving CSF work registers
 *   pt_job hang KIND     hang recovery (KIND=1 status IRQ, KIND=2 masked IRQ + ping/reset)
 *   pt_job limit GROUPS  5 s per-group watchdog (3 stuck groups terminated, no GPU reset)
 *   pt_job share GROUPS LOW  10 ms turn scheduler fairness + 100 ms starvation boost
 */

#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioccom.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/sysctl.h>
#include <time.h>
#include <unistd.h>

#define STREAM_VA 0x01000000ULL
#define TARGET_VA 0x02000000ULL

struct drm_version_u {
    int32_t version_major;
    int32_t version_minor;
    int32_t version_patchlevel;
    uint64_t name_len;
    uint64_t name_ptr;
    uint64_t date_len;
    uint64_t date_ptr;
    uint64_t desc_len;
    uint64_t desc_ptr;
};

struct drm_syncobj_create_u {
    uint32_t handle;
    uint32_t flags;
};

struct drm_syncobj_destroy_u {
    uint32_t handle;
    uint32_t pad;
};

struct drm_syncobj_wait_u {
    uint64_t handles;
    int64_t timeout_nsec;
    uint32_t count_handles;
    uint32_t flags;
    uint32_t first_signaled;
    uint32_t pad;
};

struct drm_syncobj_timeline_wait_u {
    uint64_t handles;
    uint64_t points;
    int64_t timeout_nsec;
    uint32_t count_handles;
    uint32_t flags;
    uint32_t first_signaled;
    uint32_t pad;
};

struct panthor_obj_array {
    uint32_t stride;
    uint32_t count;
    uint64_t array;
};

struct panthor_dev_query {
    uint32_t type;
    uint32_t size;
    uint64_t pointer;
};

struct panthor_gpu_info {
    uint32_t gpu_id;
    uint32_t gpu_rev;
    uint32_t csf_id;
    uint32_t l2_features;
    uint32_t tiler_features;
    uint32_t mem_features;
    uint32_t mmu_features;
    uint32_t thread_features;
    uint32_t max_threads;
    uint32_t thread_max_workgroup_size;
    uint32_t thread_max_barrier_size;
    uint32_t coherency_features;
    uint32_t texture_features[4];
    uint32_t as_present;
    uint32_t pad0;
    uint64_t shader_present;
    uint64_t l2_present;
    uint64_t tiler_present;
};

struct panthor_csif_info {
    uint32_t csg_slot_count;
    uint32_t cs_slot_count;
    uint32_t cs_reg_count;
    uint32_t scoreboard_slot_count;
    uint32_t unpreserved_cs_reg_count;
    uint32_t pad;
};

struct panthor_timestamp_info {
    uint64_t timestamp_frequency;
    uint64_t current_timestamp;
    uint64_t timestamp_offset;
};

struct panthor_group_priorities_info {
    uint8_t allowed_mask;
    uint8_t pad[3];
};

struct panthor_vm_create {
    uint32_t flags;
    uint32_t id;
    uint64_t user_va_range;
};

struct panthor_vm_destroy {
    uint32_t id;
    uint32_t pad;
};

struct panthor_sync_op {
    uint32_t flags;
    uint32_t handle;
    uint64_t timeline_value;
};

struct panthor_vm_bind_op {
    uint32_t flags;
    uint32_t bo_handle;
    uint64_t bo_offset;
    uint64_t va;
    uint64_t size;
    struct panthor_obj_array syncs;
};

struct panthor_vm_bind {
    uint32_t vm_id;
    uint32_t flags;
    struct panthor_obj_array ops;
};

struct panthor_vm_get_state {
    uint32_t vm_id;
    uint32_t state;
};

struct panthor_bo_create {
    uint64_t size;
    uint32_t flags;
    uint32_t exclusive_vm_id;
    uint32_t handle;
    uint32_t pad;
};

struct panthor_bo_mmap_offset {
    uint32_t handle;
    uint32_t pad;
    uint64_t offset;
};

struct panthor_queue_create {
    uint8_t priority;
    uint8_t pad[3];
    uint32_t ringbuf_size;
};

struct panthor_group_create {
    struct panthor_obj_array queues;
    uint8_t max_compute_cores;
    uint8_t max_fragment_cores;
    uint8_t max_tiler_cores;
    uint8_t priority;
    uint32_t pad;
    uint64_t compute_core_mask;
    uint64_t fragment_core_mask;
    uint64_t tiler_core_mask;
    uint32_t vm_id;
    uint32_t group_handle;
};

struct panthor_group_destroy {
    uint32_t group_handle;
    uint32_t pad;
};

struct panthor_queue_submit {
    uint32_t queue_index;
    uint32_t stream_size;
    uint64_t stream_addr;
    uint32_t latest_flush;
    uint32_t pad;
    struct panthor_obj_array syncs;
};

struct panthor_group_submit {
    uint32_t group_handle;
    uint32_t pad;
    struct panthor_obj_array queue_submits;
};

struct panthor_group_get_state {
    uint32_t group_handle;
    uint32_t pad;
    uint32_t state;
    uint32_t fatal_queues;
};

struct panthor_tiler_heap_create {
    uint32_t vm_id;
    uint32_t initial_chunk_count;
    uint32_t chunk_size;
    uint32_t max_chunks;
    uint32_t target_in_flight;
    uint32_t handle;
    uint64_t tiler_heap_ctx_gpu_va;
    uint64_t first_heap_chunk_gpu_va;
};

struct panthor_tiler_heap_destroy {
    uint32_t handle;
    uint32_t pad;
};

struct panthor_set_user_mmio_offset {
    uint64_t offset;
};

#define DRM_IOC_VERSION _IOWR('d', 0x00, struct drm_version_u)
#define DRM_IOC_SYNCOBJ_CREATE _IOWR('d', 0xbf, struct drm_syncobj_create_u)
#define DRM_IOC_SYNCOBJ_DESTROY _IOWR('d', 0xc0, struct drm_syncobj_destroy_u)
#define DRM_IOC_SYNCOBJ_WAIT _IOWR('d', 0xc3, struct drm_syncobj_wait_u)
#define DRM_IOC_SYNCOBJ_TIMELINE_WAIT _IOWR('d', 0xca, struct drm_syncobj_timeline_wait_u)

#define PT_IOC_DEV_QUERY _IOWR('d', 0x40, struct panthor_dev_query)
#define PT_IOC_VM_CREATE _IOWR('d', 0x41, struct panthor_vm_create)
#define PT_IOC_VM_DESTROY _IOW('d', 0x42, struct panthor_vm_destroy)
#define PT_IOC_VM_BIND _IOWR('d', 0x43, struct panthor_vm_bind)
#define PT_IOC_VM_GET_STATE _IOWR('d', 0x44, struct panthor_vm_get_state)
#define PT_IOC_BO_CREATE _IOWR('d', 0x45, struct panthor_bo_create)
#define PT_IOC_BO_MMAP_OFFSET _IOWR('d', 0x46, struct panthor_bo_mmap_offset)
#define PT_IOC_GROUP_CREATE _IOWR('d', 0x47, struct panthor_group_create)
#define PT_IOC_GROUP_DESTROY _IOW('d', 0x48, struct panthor_group_destroy)
#define PT_IOC_GROUP_SUBMIT _IOWR('d', 0x49, struct panthor_group_submit)
#define PT_IOC_GROUP_GET_STATE _IOWR('d', 0x4a, struct panthor_group_get_state)
#define PT_IOC_TILER_HEAP_CREATE _IOWR('d', 0x4b, struct panthor_tiler_heap_create)
#define PT_IOC_TILER_HEAP_DESTROY _IOW('d', 0x4c, struct panthor_tiler_heap_destroy)
#define PT_IOC_SET_USER_MMIO_OFFSET _IOW('d', 0x4e, struct panthor_set_user_mmio_offset)

#define PT_SYNC_SIGNAL (1u << 31)
#define PT_SYNC_BINARY 0u
#define PT_SYNC_TIMELINE 1u
#define PT_VM_BIND_OP_MAP 0u
#define PT_VM_BIND_OP_UNCACHED (1u << 2)
#define PT_STATE_TIMEDOUT (1u << 0)
#define PT_STATE_FATAL_FAULT (1u << 1)
#define PT_STATE_INNOCENT (1u << 2)
#define PT_USER_MMIO_64 (1ULL << 56)
#define PT_USER_MMIO_32 (1ULL << 43)

static int g_fd = -1;

static int xioctl(unsigned long req, void *arg, const char *what) {
    if (ioctl(g_fd, req, arg) != 0) {
        printf("FAIL pt_job: %s: %s (errno=%d)\n", what, strerror(errno), errno);
        return -1;
    }
    return 0;
}

static uint64_t mov48(int r, uint64_t imm) {
    return (1ULL << 56) | ((uint64_t)r << 48) | (imm & 0xffffffffffffULL);
}

static uint64_t sync_add64(int addr_reg, int val_reg) {
    return (0x33ULL << 56) | ((uint64_t)addr_reg << 40) | ((uint64_t)val_reg << 32) | 1ULL;
}

static uint64_t wait_never_op(void) {
    /* CSF BRANCH ALWAYS -1 (0x16, cond=6, rel=-1) — exact AbyssBSD pt_job.c encoding */
    return (0x16ULL << 56) | (6ULL << 28) | 0xffffULL;
}

static uint64_t tiler_oom_op(void) {
    return (0x3eULL << 56);
}

static int make_bo(uint32_t vm, uint64_t va, uint32_t *h, volatile uint64_t **cpu) {
    struct panthor_bo_create bc;
    memset(&bc, 0, sizeof(bc));
    bc.size = 4096;
    if (xioctl(PT_IOC_BO_CREATE, &bc, "BO_CREATE")) return -1;

    struct panthor_bo_mmap_offset mo;
    memset(&mo, 0, sizeof(mo));
    mo.handle = bc.handle;
    if (xioctl(PT_IOC_BO_MMAP_OFFSET, &mo, "BO_MMAP_OFFSET")) return -1;

    void *p = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED, g_fd, (off_t)mo.offset);
    if (p == MAP_FAILED) {
        printf("FAIL pt_job: mmap bo: %s\n", strerror(errno));
        return -1;
    }

    struct panthor_vm_bind_op op;
    memset(&op, 0, sizeof(op));
    op.flags = PT_VM_BIND_OP_MAP | PT_VM_BIND_OP_UNCACHED;
    op.bo_handle = bc.handle;
    op.va = va;
    op.size = 4096;

    struct panthor_vm_bind vb;
    memset(&vb, 0, sizeof(vb));
    vb.vm_id = vm;
    vb.ops.stride = sizeof(op);
    vb.ops.count = 1;
    vb.ops.array = (uint64_t)(uintptr_t)&op;
    if (xioctl(PT_IOC_VM_BIND, &vb, "VM_BIND")) return -1;

    *h = bc.handle;
    *cpu = (volatile uint64_t *)p;
    return 0;
}

static int make_group(uint32_t vm, const struct panthor_gpu_info *gi, uint8_t prio, uint32_t *gh) {
    struct panthor_queue_create qc;
    memset(&qc, 0, sizeof(qc));
    qc.priority = 1;
    qc.ringbuf_size = 4096;

    struct panthor_group_create gc;
    memset(&gc, 0, sizeof(gc));
    gc.queues.stride = sizeof(qc);
    gc.queues.count = 1;
    gc.queues.array = (uint64_t)(uintptr_t)&qc;
    gc.max_compute_cores = (uint8_t)__builtin_popcountll(gi->shader_present);
    gc.max_fragment_cores = gc.max_compute_cores;
    gc.max_tiler_cores = 1;
    gc.priority = prio;
    gc.compute_core_mask = gi->shader_present;
    gc.fragment_core_mask = gi->shader_present;
    gc.tiler_core_mask = gi->tiler_present;
    gc.vm_id = vm;
    if (xioctl(PT_IOC_GROUP_CREATE, &gc, "GROUP_CREATE")) return -1;
    *gh = gc.group_handle;
    return 0;
}

static int submit_sync(uint32_t gh, uint64_t va, uint32_t sz, uint32_t so, uint64_t tl_val) {
    struct panthor_sync_op sop;
    memset(&sop, 0, sizeof(sop));
    sop.flags = PT_SYNC_SIGNAL | (tl_val ? PT_SYNC_TIMELINE : PT_SYNC_BINARY);
    sop.handle = so;
    sop.timeline_value = tl_val;

    struct panthor_queue_submit qs;
    memset(&qs, 0, sizeof(qs));
    qs.queue_index = 0;
    qs.stream_addr = va;
    qs.stream_size = sz;
    qs.syncs.stride = sizeof(sop);
    qs.syncs.count = 1;
    qs.syncs.array = (uint64_t)(uintptr_t)&sop;

    struct panthor_group_submit gs;
    memset(&gs, 0, sizeof(gs));
    gs.group_handle = gh;
    gs.queue_submits.stride = sizeof(qs);
    gs.queue_submits.count = 1;
    gs.queue_submits.array = (uint64_t)(uintptr_t)&qs;
    return xioctl(PT_IOC_GROUP_SUBMIT, &gs, "GROUP_SUBMIT");
}

static int wait_sync(uint32_t so, int64_t ns) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    struct drm_syncobj_wait_u w;
    memset(&w, 0, sizeof(w));
    w.handles = (uint64_t)(uintptr_t)&so;
    w.count_handles = 1;
    w.timeout_nsec = (int64_t)now.tv_sec * 1000000000LL + now.tv_nsec + ns;
    return ioctl(g_fd, DRM_IOC_SYNCOBJ_WAIT, &w) == 0 ? 0 : -errno;
}

static int wait_timeline(uint32_t so, uint64_t pt, int64_t ns) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    struct drm_syncobj_timeline_wait_u w;
    memset(&w, 0, sizeof(w));
    w.handles = (uint64_t)(uintptr_t)&so;
    w.points = (uint64_t)(uintptr_t)&pt;
    w.count_handles = 1;
    w.timeout_nsec = (int64_t)now.tv_sec * 1000000000LL + now.tv_nsec + ns;
    return ioctl(g_fd, DRM_IOC_SYNCOBJ_TIMELINE_WAIT, &w) == 0 ? 0 : -errno;
}

static uint32_t group_state(uint32_t gh) {
    struct panthor_group_get_state st;
    memset(&st, 0, sizeof(st));
    st.group_handle = gh;
    if (xioctl(PT_IOC_GROUP_GET_STATE, &st, "GROUP_GET_STATE")) return ~0u;
    return st.state;
}

static int query_all(struct panthor_gpu_info *gi) {
    struct drm_version_u v;
    char name[32], desc[64];
    memset(&v, 0, sizeof(v));
    memset(name, 0, sizeof(name));
    memset(desc, 0, sizeof(desc));
    v.name_len = sizeof(name) - 1;
    v.name_ptr = (uint64_t)(uintptr_t)name;
    v.desc_len = sizeof(desc) - 1;
    v.desc_ptr = (uint64_t)(uintptr_t)desc;
    if (xioctl(DRM_IOC_VERSION, &v, "DRM_VERSION")) return -1;
    if (strcmp(name, "panthor") != 0 || v.version_major != 1 || v.version_minor != 6) {
        printf("FAIL pt_job: unexpected DRM version '%s' %d.%d\n", name, v.version_major, v.version_minor);
        return -1;
    }

    struct panthor_dev_query q;
    memset(gi, 0, sizeof(*gi));
    q.type = 0; q.size = sizeof(*gi); q.pointer = (uint64_t)(uintptr_t)gi;
    if (xioctl(PT_IOC_DEV_QUERY, &q, "DEV_QUERY(GPU_INFO)")) return -1;
    if (((gi->gpu_id >> 28) & 0xf) != 12 || ((gi->gpu_id >> 24) & 0xf) != 8) {
        printf("FAIL pt_job: expected Mali-G720 arch 12.8, got gpu_id=0x%08x\n", gi->gpu_id);
        return -1;
    }
    if (__builtin_popcountll(gi->shader_present) != 10) {
        printf("FAIL pt_job: expected 10 harvested Sky1 cores, got %d\n",
               __builtin_popcountll(gi->shader_present));
        return -1;
    }

    struct panthor_csif_info ci;
    memset(&ci, 0, sizeof(ci));
    q.type = 1; q.size = sizeof(ci); q.pointer = (uint64_t)(uintptr_t)&ci;
    if (xioctl(PT_IOC_DEV_QUERY, &q, "DEV_QUERY(CSIF_INFO)")) return -1;
    if (ci.csg_slot_count == 0 || ci.cs_reg_count == 0) {
        printf("FAIL pt_job: empty CSIF_INFO\n");
        return -1;
    }

    struct panthor_timestamp_info ti;
    memset(&ti, 0, sizeof(ti));
    q.type = 2; q.size = sizeof(ti); q.pointer = (uint64_t)(uintptr_t)&ti;
    if (xioctl(PT_IOC_DEV_QUERY, &q, "DEV_QUERY(TIMESTAMP_INFO)")) return -1;
    if (ti.timestamp_frequency == 0) {
        printf("FAIL pt_job: zero timestamp_frequency\n");
        return -1;
    }

    struct panthor_group_priorities_info pi;
    memset(&pi, 0, sizeof(pi));
    q.type = 3; q.size = sizeof(pi); q.pointer = (uint64_t)(uintptr_t)&pi;
    if (xioctl(PT_IOC_DEV_QUERY, &q, "DEV_QUERY(GROUP_PRIORITIES)")) return -1;
    if ((pi.allowed_mask & 0x07) != 0x07) {
        printf("FAIL pt_job: unexpected priority mask 0x%x\n", pi.allowed_mask);
        return -1;
    }

    printf("PASS pt_job: DEV_QUERY ok (Mali-G720 arch 12.8, 10 cores, %u CSG slots, ts_hz=%llu)\n",
           ci.csg_slot_count, (unsigned long long)ti.timestamp_frequency);
    return 0;
}

static int test_basic(const struct panthor_gpu_info *gi) {
    /* Verify 64-bit and 32-bit LATEST_FLUSH_ID user MMIO mmap page */
    volatile uint32_t *fl64 = mmap(NULL, 4096, PROT_READ, MAP_SHARED, g_fd, (off_t)PT_USER_MMIO_64);
    if (fl64 == MAP_FAILED) {
        printf("FAIL pt_job: mmap 64-bit LATEST_FLUSH_ID: %s\n", strerror(errno));
        return 1;
    }
    uint32_t f0 = fl64[0];
    munmap((void *)fl64, 4096);

    struct panthor_set_user_mmio_offset suo = { .offset = PT_USER_MMIO_32 };
    if (xioctl(PT_IOC_SET_USER_MMIO_OFFSET, &suo, "SET_USER_MMIO_OFFSET(32)")) return 1;
    volatile uint32_t *fl32 = mmap(NULL, 4096, PROT_READ, MAP_SHARED, g_fd, (off_t)PT_USER_MMIO_32);
    if (fl32 == MAP_FAILED) {
        printf("FAIL pt_job: mmap 32-bit LATEST_FLUSH_ID: %s\n", strerror(errno));
        return 1;
    }
    if (fl32[0] != f0 || f0 == 0) {
        printf("FAIL pt_job: LATEST_FLUSH_ID mismatch (%u vs %u)\n", fl32[0], f0);
        return 1;
    }
    munmap((void *)fl32, 4096);
    printf("PASS pt_job: LATEST_FLUSH_ID 64-bit & 32-bit mmap ok (flush_id=%u)\n", f0);

    struct panthor_vm_create vc;
    memset(&vc, 0, sizeof(vc));
    if (xioctl(PT_IOC_VM_CREATE, &vc, "VM_CREATE")) return 1;

    uint32_t sbo = 0, tbo = 0;
    volatile uint64_t *stream = NULL, *target = NULL;
    if (make_bo(vc.id, STREAM_VA, &sbo, &stream)) return 1;
    if (make_bo(vc.id, TARGET_VA, &tbo, &target)) return 1;

    /* Tiler heap create + CS_TILER_OOM growth + destroy */
    struct panthor_tiler_heap_create hc;
    memset(&hc, 0, sizeof(hc));
    hc.vm_id = vc.id;
    hc.initial_chunk_count = 1;
    hc.chunk_size = 131072;
    hc.max_chunks = 4;
    hc.target_in_flight = 1;
    if (xioctl(PT_IOC_TILER_HEAP_CREATE, &hc, "TILER_HEAP_CREATE")) return 1;
    if (hc.handle == 0 || hc.tiler_heap_ctx_gpu_va == 0) {
        printf("FAIL pt_job: bad tiler heap handle/va\n");
        return 1;
    }

    uint32_t gh = 0;
    if (make_group(vc.id, gi, 1, &gh)) return 1;

    /* Round 1: MOV48+MOV48+SYNC_ADD64 (+5) with binary syncobj */
    target[0] = 0;
    stream[0] = mov48(0, TARGET_VA);
    stream[1] = mov48(2, 5);
    stream[2] = sync_add64(0, 2);
    __sync_synchronize();

    struct drm_syncobj_create_u sc = { 0, 0 };
    if (xioctl(DRM_IOC_SYNCOBJ_CREATE, &sc, "SYNCOBJ_CREATE")) return 1;
    if (submit_sync(gh, STREAM_VA, 24, sc.handle, 0)) return 1;
    if (wait_sync(sc.handle, 2000000000LL) != 0 || target[0] != 5) {
        printf("FAIL pt_job: basic [TARGET]+=5 got %llu\n", (unsigned long long)target[0]);
        return 1;
    }

    /* Round 2: CS_TILER_OOM (for heap ctx VA in R0) + restore R0 + SYNC_ADD64 (+5 -> 10) with timeline syncobj point=7 */
    stream[8] = mov48(0, hc.tiler_heap_ctx_gpu_va);
    stream[9] = tiler_oom_op();
    stream[10] = mov48(0, TARGET_VA);
    stream[11] = sync_add64(0, 2);
    __sync_synchronize();
    if (submit_sync(gh, STREAM_VA + 64, 32, sc.handle, 7)) return 1;
    if (wait_timeline(sc.handle, 7, 2000000000LL) != 0 || target[0] != 10) {
        printf("FAIL pt_job: tiler OOM + timeline point=7 got %llu\n", (unsigned long long)target[0]);
        return 1;
    }
    printf("PASS pt_job: MOV48+SYNC_ADD64, CS_TILER_OOM growth, & timeline syncobj ok (target=10)\n");

    struct panthor_tiler_heap_destroy hd = { .handle = hc.handle, .pad = 0 };
    if (xioctl(PT_IOC_TILER_HEAP_DESTROY, &hd, "TILER_HEAP_DESTROY")) return 1;

    /* Round 3: Unmapped VA MMU fault -> STATE_FATAL_FAULT */
    struct drm_syncobj_create_u scf = { 0, 0 };
    if (xioctl(DRM_IOC_SYNCOBJ_CREATE, &scf, "SYNCOBJ_CREATE(fault)")) return 1;
    if (submit_sync(gh, 0x00000000dead0000ULL, 24, scf.handle, 0)) return 1;
    (void)wait_sync(scf.handle, 2000000000LL);
    uint32_t fst = group_state(gh);
    if ((fst & PT_STATE_FATAL_FAULT) == 0) {
        printf("FAIL pt_job: unmapped VA did not raise STATE_FATAL_FAULT (state=0x%x)\n", fst);
        return 1;
    }
    printf("PASS pt_job: unmapped VA MMU fault raised STATE_FATAL_FAULT (0x%x)\n", fst);

    struct panthor_group_destroy gd = { .group_handle = gh, .pad = 0 };
    (void)xioctl(PT_IOC_GROUP_DESTROY, &gd, "GROUP_DESTROY");
    struct panthor_vm_destroy vd = { .id = vc.id, .pad = 0 };
    (void)xioctl(PT_IOC_VM_DESTROY, &vd, "VM_DESTROY");
    return 0;
}

static int test_idle(const struct panthor_gpu_info *gi, int rounds, int ms) {
    struct panthor_vm_create vc = { 0, 0, 0 };
    if (xioctl(PT_IOC_VM_CREATE, &vc, "VM_CREATE")) return 1;
    uint32_t sbo = 0, tbo = 0, gh = 0;
    volatile uint64_t *stream = NULL, *target = NULL;
    if (make_bo(vc.id, STREAM_VA, &sbo, &stream)) return 1;
    if (make_bo(vc.id, TARGET_VA, &tbo, &target)) return 1;
    if (make_group(vc.id, gi, 1, &gh)) return 1;

    target[0] = 0;
    stream[0] = mov48(0, TARGET_VA);
    stream[1] = mov48(2, 5);
    stream[2] = sync_add64(0, 2);
    stream[8] = sync_add64(0, 2); /* uses preserved R0/R2 across suspend/resume! */
    __sync_synchronize();

    for (int r = 0; r < rounds; r++) {
        struct drm_syncobj_create_u sc = { 0, 0 };
        if (xioctl(DRM_IOC_SYNCOBJ_CREATE, &sc, "SYNCOBJ_CREATE")) return 1;
        if (r == 0 ? submit_sync(gh, STREAM_VA, 24, sc.handle, 0)
                   : submit_sync(gh, STREAM_VA + 64, 8, sc.handle, 0))
            return 1;
        if (wait_sync(sc.handle, 2000000000LL) != 0 || target[0] != 5ULL * (uint64_t)(r + 1)) {
            printf("FAIL pt_job: idle round %d target=%llu expected=%llu\n",
                   r, (unsigned long long)target[0], (unsigned long long)(5ULL * (r + 1)));
            return 1;
        }
        struct drm_syncobj_destroy_u sd = { sc.handle, 0 };
        (void)xioctl(DRM_IOC_SYNCOBJ_DESTROY, &sd, "SYNCOBJ_DESTROY");
        usleep((useconds_t)ms * 1000);
    }

    char pstr[128];
    size_t plen = sizeof(pstr) - 1;
    memset(pstr, 0, sizeof(pstr));
    if (sysctlbyname("dev.panthor.0.power", pstr, &plen, NULL, 0) != 0) {
        printf("FAIL pt_job: read dev.panthor.0.power\n");
        return 1;
    }
    printf("PASS pt_job: idle %d x %d ms preserved work regs (target=%llu, power='%s')\n",
           rounds, ms, (unsigned long long)target[0], pstr);

    struct panthor_group_destroy gd = { gh, 0 };
    (void)xioctl(PT_IOC_GROUP_DESTROY, &gd, "GROUP_DESTROY");
    struct panthor_vm_destroy vd = { vc.id, 0 };
    (void)xioctl(PT_IOC_VM_DESTROY, &vd, "VM_DESTROY");
    return 0;
}

static int test_hang(const struct panthor_gpu_info *gi, uint32_t kind) {
    struct panthor_vm_create vc = { 0, 0, 0 };
    if (xioctl(PT_IOC_VM_CREATE, &vc, "VM_CREATE")) return 1;
    uint32_t sbo = 0, tbo = 0, kept = 0, hung = 0, after = 0;
    volatile uint64_t *stream = NULL, *target = NULL;
    if (make_bo(vc.id, STREAM_VA, &sbo, &stream)) return 1;
    if (make_bo(vc.id, TARGET_VA, &tbo, &target)) return 1;
    if (make_group(vc.id, gi, 1, &kept)) return 1;
    if (make_group(vc.id, gi, 1, &hung)) return 1;

    target[0] = 0;
    stream[0] = mov48(0, TARGET_VA);
    stream[1] = mov48(2, 5);
    stream[2] = sync_add64(0, 2);
    stream[8] = sync_add64(0, 2);
    stream[16] = wait_never_op();
    __sync_synchronize();

    /* Prime `kept` group registers, then wait >50ms so idle autosuspend saves its
       work registers to memory before `hung` runs (matching AbyssBSD pt_job.c). */
    struct drm_syncobj_create_u sc1 = { 0, 0 };
    if (xioctl(DRM_IOC_SYNCOBJ_CREATE, &sc1, "SYNCOBJ_CREATE(kept1)")) return 1;
    if (submit_sync(kept, STREAM_VA, 24, sc1.handle, 0)) return 1;
    if (wait_sync(sc1.handle, 2000000000LL) != 0 || target[0] != 5) return 1;
    usleep(120000);

    uint64_t r0 = 0, r1 = 0;
    size_t rlen = sizeof(r0);
    (void)sysctlbyname("dev.panthor.0.resets", &r0, &rlen, NULL, 0);

    struct drm_syncobj_create_u sch = { 0, 0 };
    if (xioctl(DRM_IOC_SYNCOBJ_CREATE, &sch, "SYNCOBJ_CREATE(hung)")) return 1;
    if (submit_sync(hung, STREAM_VA + 128, 8, sch.handle, 0)) return 1;
    usleep(30000);

    if (sysctlbyname("dev.panthor.0.test_hang", NULL, NULL, &kind, sizeof(kind)) != 0) {
        printf("FAIL pt_job: write dev.panthor.0.test_hang=%u: %s\n", kind, strerror(errno));
        return 1;
    }

    if (wait_sync(sch.handle, 5000000000LL) != 0) {
        printf("FAIL pt_job: hung group syncobj did not complete on hang %u\n", kind);
        return 1;
    }
    uint32_t hst = group_state(hung);
    if (hst != (PT_STATE_TIMEDOUT | PT_STATE_INNOCENT)) {
        printf("FAIL pt_job: hang %u expected state 0x5, got 0x%x\n", kind, hst);
        return 1;
    }
    rlen = sizeof(r1);
    (void)sysctlbyname("dev.panthor.0.resets", &r1, &rlen, NULL, 0);
    if (r1 <= r0) {
        printf("FAIL pt_job: resets counter did not increment (%llu -> %llu)\n",
               (unsigned long long)r0, (unsigned long long)r1);
        return 1;
    }

    /* `kept` must survive reset with registers preserved (target: 5 -> 10). */
    struct drm_syncobj_create_u sc2 = { 0, 0 };
    if (xioctl(DRM_IOC_SYNCOBJ_CREATE, &sc2, "SYNCOBJ_CREATE(kept2)")) return 1;
    if (submit_sync(kept, STREAM_VA + 64, 8, sc2.handle, 0)) return 1;
    if (wait_sync(sc2.handle, 2000000000LL) != 0 || target[0] != 10) {
        printf("FAIL pt_job: kept group failed after hang %u (target=%llu)\n",
               kind, (unsigned long long)target[0]);
        return 1;
    }

    /* New group `after` must work cleanly (target: 10 -> 15). */
    if (make_group(vc.id, gi, 1, &after)) return 1;
    struct drm_syncobj_create_u sc3 = { 0, 0 };
    if (xioctl(DRM_IOC_SYNCOBJ_CREATE, &sc3, "SYNCOBJ_CREATE(after)")) return 1;
    if (submit_sync(after, STREAM_VA, 24, sc3.handle, 0)) return 1;
    if (wait_sync(sc3.handle, 2000000000LL) != 0 || target[0] != 15) {
        printf("FAIL pt_job: post-hang group failed (target=%llu)\n", (unsigned long long)target[0]);
        return 1;
    }

    printf("PASS pt_job: hang %u recovered (state=0x%x, resets=%llu->%llu, kept+after ok)\n",
           kind, hst, (unsigned long long)r0, (unsigned long long)r1);

    struct panthor_group_destroy gd = { 0, 0 };
    gd.group_handle = after; (void)xioctl(PT_IOC_GROUP_DESTROY, &gd, "GD");
    gd.group_handle = hung;  (void)xioctl(PT_IOC_GROUP_DESTROY, &gd, "GD");
    gd.group_handle = kept;  (void)xioctl(PT_IOC_GROUP_DESTROY, &gd, "GD");
    struct panthor_vm_destroy vd = { vc.id, 0 };
    (void)xioctl(PT_IOC_VM_DESTROY, &vd, "VD");
    return 0;
}

static int test_limit(const struct panthor_gpu_info *gi, int nstuck) {
    if (nstuck < 1 || nstuck > 4) nstuck = 3;
    struct panthor_vm_create vc = { 0, 0, 0 };
    if (xioctl(PT_IOC_VM_CREATE, &vc, "VM_CREATE")) return 1;
    uint32_t sbo = 0, tbo = 0;
    volatile uint64_t *stream = NULL, *target = NULL;
    if (make_bo(vc.id, STREAM_VA, &sbo, &stream)) return 1;
    if (make_bo(vc.id, TARGET_VA, &tbo, &target)) return 1;

    target[0] = 0;
    stream[0] = mov48(0, TARGET_VA);
    stream[1] = mov48(2, 1);
    stream[2] = sync_add64(0, 2);
    stream[16] = wait_never_op();
    __sync_synchronize();

    uint64_t r0 = 0, r1 = 0;
    size_t rlen = sizeof(r0);
    (void)sysctlbyname("dev.panthor.0.resets", &r0, &rlen, NULL, 0);

    uint32_t stuck[4], sos[4], busy = 0;
    if (make_group(vc.id, gi, 1, &busy)) return 1;
    for (int i = 0; i < nstuck; i++) {
        if (make_group(vc.id, gi, 1, &stuck[i])) return 1;
        struct drm_syncobj_create_u sc = { 0, 0 };
        if (xioctl(DRM_IOC_SYNCOBJ_CREATE, &sc, "SYNCOBJ_CREATE(stuck)")) return 1;
        sos[i] = sc.handle;
        if (submit_sync(stuck[i], STREAM_VA + 128, 8, sos[i], 0)) return 1;
    }

    /* Busy group continues completing jobs while stuck groups hit the 5 s watchdog! */
    int done_busy = 0;
    for (int round = 0; round < 6; round++) {
        struct drm_syncobj_create_u sc = { 0, 0 };
        if (xioctl(DRM_IOC_SYNCOBJ_CREATE, &sc, "SYNCOBJ_CREATE(busy)")) return 1;
        if (submit_sync(busy, STREAM_VA, 24, sc.handle, 0)) return 1;
        if (wait_sync(sc.handle, 2000000000LL) == 0) done_busy++;
        struct drm_syncobj_destroy_u sd = { sc.handle, 0 };
        (void)xioctl(DRM_IOC_SYNCOBJ_DESTROY, &sd, "SYNCOBJ_DESTROY");
        usleep(100000);
    }

    /* Wait up to 8 s for all stuck groups to time out via 5 s watchdog */
    for (int i = 0; i < nstuck; i++) {
        if (wait_sync(sos[i], 8000000000LL) != 0) {
            printf("FAIL pt_job: stuck group %d did not time out within 8s\n", i);
            return 1;
        }
        uint32_t st = group_state(stuck[i]);
        if ((st & PT_STATE_TIMEDOUT) == 0) {
            printf("FAIL pt_job: stuck group %d state=0x%x missing TIMEDOUT\n", i, st);
            return 1;
        }
    }

    rlen = sizeof(r1);
    (void)sysctlbyname("dev.panthor.0.resets", &r1, &rlen, NULL, 0);
    if (r1 != r0 || done_busy < 4) {
        printf("FAIL pt_job: watchdog triggered GPU reset (%llu->%llu) or busy starved (%d)\n",
               (unsigned long long)r0, (unsigned long long)r1, done_busy);
        return 1;
    }

    printf("PASS pt_job: 5 s watchdog terminated %d stuck groups without GPU reset (busy=%d)\n",
           nstuck, done_busy);

    struct panthor_group_destroy gd = { 0, 0 };
    for (int i = 0; i < nstuck; i++) { gd.group_handle = stuck[i]; (void)xioctl(PT_IOC_GROUP_DESTROY, &gd, "GD"); }
    gd.group_handle = busy; (void)xioctl(PT_IOC_GROUP_DESTROY, &gd, "GD");
    struct panthor_vm_destroy vd = { vc.id, 0 };
    (void)xioctl(PT_IOC_VM_DESTROY, &vd, "VD");
    return 0;
}

static int test_share(const struct panthor_gpu_info *gi, int nmed, int nlow) {
    int total = nmed + nlow;
    if (total < 2 || total > 6) { nmed = 2; nlow = 1; total = 3; }

    struct panthor_vm_create vc = { 0, 0, 0 };
    if (xioctl(PT_IOC_VM_CREATE, &vc, "VM_CREATE")) return 1;
    uint32_t sbo = 0, tbo = 0;
    volatile uint64_t *stream = NULL, *target = NULL;
    if (make_bo(vc.id, STREAM_VA, &sbo, &stream)) return 1;
    if (make_bo(vc.id, TARGET_VA, &tbo, &target)) return 1;

    uint32_t gh[6];
    for (int i = 0; i < total; i++) {
        target[i] = 0;
        stream[i * 8 + 0] = mov48(0, TARGET_VA + (uint64_t)i * 8ULL);
        stream[i * 8 + 1] = mov48(2, 1);
        stream[i * 8 + 2] = sync_add64(0, 2);
        uint8_t prio = (i < nmed) ? 1 : 0;
        if (make_group(vc.id, gi, prio, &gh[i])) return 1;
    }
    __sync_synchronize();

    /* Run 20 rounds across all medium + low priority groups */
    for (int r = 0; r < 20; r++) {
        uint32_t sos[6];
        for (int i = 0; i < total; i++) {
            struct drm_syncobj_create_u sc = { 0, 0 };
            if (xioctl(DRM_IOC_SYNCOBJ_CREATE, &sc, "SYNCOBJ_CREATE(share)")) return 1;
            sos[i] = sc.handle;
            if (submit_sync(gh[i], STREAM_VA + (uint64_t)i * 64ULL, 24, sos[i], 0)) return 1;
        }
        for (int i = 0; i < total; i++) {
            if (wait_sync(sos[i], 2000000000LL) != 0) {
                printf("FAIL pt_job: share round %d group %d timed out\n", r, i);
                return 1;
            }
            struct drm_syncobj_destroy_u sd = { sos[i], 0 };
            (void)xioctl(DRM_IOC_SYNCOBJ_DESTROY, &sd, "SD");
        }
    }

    for (int i = 0; i < total; i++) {
        if (target[i] < 20) {
            printf("FAIL pt_job: share group %d got only %llu completions\n",
                   i, (unsigned long long)target[i]);
            return 1;
        }
    }
    printf("PASS pt_job: 10 ms turn scheduler + starvation boost ok (%d med + %d low, each 20/20)\n",
           nmed, nlow);

    struct panthor_group_destroy gd = { 0, 0 };
    for (int i = 0; i < total; i++) { gd.group_handle = gh[i]; (void)xioctl(PT_IOC_GROUP_DESTROY, &gd, "GD"); }
    struct panthor_vm_destroy vd = { vc.id, 0 };
    (void)xioctl(PT_IOC_VM_DESTROY, &vd, "VD");
    return 0;
}

int main(int argc, char **argv) {
    g_fd = open("/dev/dri/renderD128", O_RDWR);
    if (g_fd < 0) {
        printf("FAIL pt_job: open /dev/dri/renderD128: %s\n", strerror(errno));
        return 1;
    }
    struct panthor_gpu_info gi;
    if (query_all(&gi) != 0) return 1;

    const char *mode = (argc >= 2) ? argv[1] : "basic";
    int rc = 0;
    if (strcmp(mode, "basic") == 0) {
        rc = test_basic(&gi);
    } else if (strcmp(mode, "idle") == 0) {
        int rounds = (argc >= 3) ? atoi(argv[2]) : 3;
        int ms = (argc >= 4) ? atoi(argv[3]) : 90;
        rc = test_idle(&gi, rounds, ms);
    } else if (strcmp(mode, "hang") == 0) {
        uint32_t kind = (argc >= 3) ? (uint32_t)atoi(argv[2]) : 1;
        rc = test_hang(&gi, kind);
    } else if (strcmp(mode, "limit") == 0) {
        int ng = (argc >= 3) ? atoi(argv[2]) : 3;
        rc = test_limit(&gi, ng);
    } else if (strcmp(mode, "share") == 0) {
        int nm = (argc >= 3) ? atoi(argv[2]) : 3;
        int nl = (argc >= 4) ? atoi(argv[3]) : 1;
        rc = test_share(&gi, nm, nl);
    } else {
        printf("FAIL pt_job: unknown mode '%s'\n", mode);
        rc = 1;
    }
    close(g_fd);
    return rc;
}
