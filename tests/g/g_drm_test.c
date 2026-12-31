/* SPDX-License-Identifier: BSD-2-Clause */
/* Copyright (c) 2026, James R Kane */
/*
 * Track G1-G2 In-Guest Verification Suite (compiled as unmodified FreeBSD ELF
 * for amd64, arm64, and riscv64). Exercises:
 *   - G1: simpledrm (/dev/dri/card0), vt(4) master hand-over, DRM struct
 *         versioning, dumb buffers, mmap, ADDFB2, atomic TEST_ONLY + commit,
 *         invalid crop rejection, seamless UEFI GOP hand-over
 *   - G2: PCI virtio_gpu (/dev/dri/card1 + /dev/dri/renderD129, 2D+Venus),
 *         PRIME dma-buf export/import/fstat/mmap/DMA_BUF_IOCTL_SYNC,
 *         cross-process AF_UNIX SCM_RIGHTS zero-copy sharing, sync_file
 *         SYNC_IOC_MERGE & SYNC_IOC_FILE_INFO, poll(2) & kqueue(2) EVFILT_READ,
 *         binary & timeline DRM syncobjs, and forced virtio_gpu unbind with
 *         ENXIO + ledger_rem==0 + 0 leaked buffers/fences + cpu_copy_bytes==0.
 */

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/ioccom.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define CHECK(cond, msg)                                                       \
    do {                                                                       \
        if (!(cond)) {                                                         \
            fprintf(stderr, "FAIL [g_drm_test:%d]: %s (errno=%d)\n", __LINE__, \
                    msg, errno);                                               \
            exit(1);                                                           \
        }                                                                      \
    } while (0)

#define FOURCC(a, b, c, d)                                                     \
    ((uint32_t)(uint8_t)(a) | ((uint32_t)(uint8_t)(b) << 8) |                  \
     ((uint32_t)(uint8_t)(c) << 16) | ((uint32_t)(uint8_t)(d) << 24))

#define DRM_FMT_XRGB8888 FOURCC('X', 'R', '2', '4')

#define DRM_CAP_DUMB_BUFFER      0x01ULL
#define DRM_CAP_PRIME            0x05ULL
#define DRM_CAP_SYNCOBJ          0x13ULL
#define DRM_CAP_SYNCOBJ_TIMELINE 0x14ULL
#define DRM_CAP_ATOMIC           0x15ULL

struct drm_version_uapi {
    int32_t version_major;
    int32_t version_minor;
    int32_t version_patchlevel;
    uint32_t pad0;
    uint64_t name_len;
    uint64_t name_ua;
    uint64_t date_len;
    uint64_t date_ua;
    uint64_t desc_len;
    uint64_t desc_ua;
};

struct drm_version_short {
    int32_t version_major;
    int32_t version_minor;
    int32_t version_patchlevel;
    uint32_t pad0;
};

struct drm_get_cap_uapi {
    uint64_t capability;
    uint64_t value;
};

struct drm_mode_create_dumb_uapi {
    uint32_t height;
    uint32_t width;
    uint32_t bpp;
    uint32_t flags;
    uint32_t handle;
    uint32_t pitch;
    uint64_t size;
};

struct drm_mode_map_dumb_uapi {
    uint32_t handle;
    uint32_t pad;
    uint64_t offset;
};

struct drm_mode_destroy_dumb_uapi {
    uint32_t handle;
};

struct drm_prime_handle_uapi {
    uint32_t handle;
    uint32_t flags;
    int32_t fd;
};

struct drm_mode_fb_cmd2_uapi {
    uint32_t fb_id;
    uint32_t width;
    uint32_t height;
    uint32_t pixel_format;
    uint32_t flags;
    uint32_t handles[4];
    uint32_t pitches[4];
    uint32_t offsets[4];
    uint32_t pad0;
    uint64_t modifier[4];
};

struct drm_mode_res_uapi {
    uint32_t count_fbs;
    uint32_t count_crtcs;
    uint32_t count_connectors;
    uint32_t count_encoders;
    uint32_t min_width;
    uint32_t max_width;
    uint32_t min_height;
    uint32_t max_height;
    uint32_t crtc_id;
    uint32_t connector_id;
    uint32_t encoder_id;
    uint32_t mode_w;
    uint32_t mode_h;
    uint32_t refresh_mhz;
};

struct drm_mode_atomic_uapi {
    uint32_t flags;
    uint32_t crtc_id;
    uint32_t fb_id;
    uint32_t src_w;
    uint32_t src_h;
    uint32_t crtc_w;
    uint32_t crtc_h;
    int32_t in_fence_fd;
    int32_t out_fence_fd;
    uint32_t pad;
};

struct drm_syncobj_create_uapi {
    uint32_t handle;
    uint32_t flags;
};

struct drm_syncobj_handle_uapi {
    uint32_t handle;
    uint32_t flags;
    int32_t fd;
    uint32_t pad;
};

struct drm_syncobj_wait_uapi {
    uint64_t handles_ua;
    int64_t timeout_nsec;
    uint32_t count_handles;
    uint32_t flags;
    uint32_t first_signaled;
    uint32_t pad;
};

struct drm_syncobj_timeline_wait_uapi {
    uint64_t handles_ua;
    uint64_t points_ua;
    int64_t timeout_nsec;
    uint32_t count_handles;
    uint32_t flags;
    uint32_t first_signaled;
    uint32_t pad;
};

struct drm_syncobj_array_uapi {
    uint64_t handles_ua;
    uint32_t count_handles;
    uint32_t pad;
};

struct drm_syncobj_timeline_array_uapi {
    uint64_t handles_ua;
    uint64_t points_ua;
    uint32_t count_handles;
    uint32_t flags;
};

struct drm_syncobj_transfer_uapi {
    uint32_t src_handle;
    uint32_t dst_handle;
    uint64_t src_point;
    uint64_t dst_point;
    uint32_t flags;
    uint32_t pad;
};

struct drm_gpu_submit_uapi {
    uint32_t vm_id;
    uint32_t src_handle;
    uint32_t dst_handle;
    uint32_t frame_seq;
    uint32_t op_flags;
    int32_t in_sync_fd;
    int32_t out_sync_fd;
    uint32_t applied_qos_tier;
    uint32_t applied_freq_khz;
    uint32_t pad;
};

struct virtgpu_getparam_uapi {
    uint64_t param;
    uint64_t value;
};

struct dmabuf_sync_uapi {
    uint64_t flags;
};

struct sync_merge_data_uapi {
    char name[32];
    int32_t fd2;
    int32_t fence;
    uint32_t flags;
    uint32_t pad;
};

struct sync_file_info_uapi {
    char name[32];
    int32_t status;
    uint32_t flags;
    uint32_t num_fences;
    uint32_t pad;
    uint64_t sync_fence_info;
};

struct sync_fence_info_uapi {
    char obj_name[32];
    char driver_name[32];
    int32_t status;
    uint32_t flags;
    uint64_t timestamp_ns;
};

#define DRM_IOCTL_VERSION            _IOWR('d', 0x00, struct drm_version_uapi)
#define DRM_IOCTL_VERSION_SHORT      _IOWR('d', 0x00, struct drm_version_short)
#define DRM_IOCTL_GET_CAP            _IOWR('d', 0x0c, struct drm_get_cap_uapi)
#define DRM_IOCTL_SET_MASTER         _IO('d', 0x1e)
#define DRM_IOCTL_DROP_MASTER        _IO('d', 0x1f)
#define DRM_IOCTL_PRIME_HANDLE_TO_FD _IOWR('d', 0x2d, struct drm_prime_handle_uapi)
#define DRM_IOCTL_PRIME_FD_TO_HANDLE _IOWR('d', 0x2e, struct drm_prime_handle_uapi)
#define DRM_IOCTL_VIRTGPU_GETPARAM   _IOWR('d', 0x43, struct virtgpu_getparam_uapi)
#define DRM_IOCTL_GPU_SUBMIT         _IOWR('d', 0x5f, struct drm_gpu_submit_uapi)
#define DRM_IOCTL_MODE_GETRESOURCES  _IOWR('d', 0xa0, struct drm_mode_res_uapi)
#define DRM_IOCTL_MODE_RMFB          _IOWR('d', 0xaf, uint32_t)
#define DRM_IOCTL_MODE_CREATE_DUMB   _IOWR('d', 0xb2, struct drm_mode_create_dumb_uapi)
#define DRM_IOCTL_MODE_MAP_DUMB      _IOWR('d', 0xb3, struct drm_mode_map_dumb_uapi)
#define DRM_IOCTL_MODE_DESTROY_DUMB  _IOWR('d', 0xb4, struct drm_mode_destroy_dumb_uapi)
#define DRM_IOCTL_MODE_ADDFB2        _IOWR('d', 0xb8, struct drm_mode_fb_cmd2_uapi)
#define DRM_IOCTL_MODE_ATOMIC        _IOWR('d', 0xbc, struct drm_mode_atomic_uapi)
#define DRM_IOCTL_SYNCOBJ_CREATE     _IOWR('d', 0xbf, struct drm_syncobj_create_uapi)
#define DRM_IOCTL_SYNCOBJ_DESTROY    _IOWR('d', 0xc0, struct drm_syncobj_create_uapi)
#define DRM_IOCTL_SYNCOBJ_HANDLE_TO_FD _IOWR('d', 0xc1, struct drm_syncobj_handle_uapi)
#define DRM_IOCTL_SYNCOBJ_FD_TO_HANDLE _IOWR('d', 0xc2, struct drm_syncobj_handle_uapi)
#define DRM_IOCTL_SYNCOBJ_WAIT       _IOWR('d', 0xc3, struct drm_syncobj_wait_uapi)
#define DRM_IOCTL_SYNCOBJ_RESET      _IOWR('d', 0xc4, struct drm_syncobj_array_uapi)
#define DRM_IOCTL_SYNCOBJ_SIGNAL     _IOWR('d', 0xc5, struct drm_syncobj_array_uapi)
#define DRM_IOCTL_SYNCOBJ_TIMELINE_WAIT   _IOWR('d', 0xca, struct drm_syncobj_timeline_wait_uapi)
#define DRM_IOCTL_SYNCOBJ_QUERY      _IOWR('d', 0xcb, struct drm_syncobj_timeline_array_uapi)
#define DRM_IOCTL_SYNCOBJ_TRANSFER   _IOWR('d', 0xcc, struct drm_syncobj_transfer_uapi)
#define DRM_IOCTL_SYNCOBJ_TIMELINE_SIGNAL _IOWR('d', 0xcd, struct drm_syncobj_timeline_array_uapi)

#define DMA_BUF_IOCTL_SYNC           _IOW('b', 0x00, struct dmabuf_sync_uapi)
#define SYNC_IOC_MERGE               _IOWR('>', 0x03, struct sync_merge_data_uapi)
#define SYNC_IOC_FILE_INFO           _IOWR('>', 0x04, struct sync_file_info_uapi)

static uint32_t sysctl_u32(const char *name) {
    uint32_t v = 0;
    size_t sz = sizeof(v);
    CHECK(sysctlbyname(name, &v, &sz, NULL, 0) == 0, name);
    return v;
}

static uint64_t sysctl_u64(const char *name) {
    uint64_t v = 0;
    size_t sz = sizeof(v);
    CHECK(sysctlbyname(name, &v, &sz, NULL, 0) == 0, name);
    return v;
}

static void sysctl_str(const char *name, char *buf, size_t cap) {
    size_t sz = cap;
    memset(buf, 0, cap);
    CHECK(sysctlbyname(name, buf, &sz, NULL, 0) == 0, name);
}

static int send_fd(int sock, int fd_to_send) {
    char dummy = 'G';
    struct iovec iov = { .iov_base = &dummy, .iov_len = 1 };
    union {
        char buf[CMSG_SPACE(sizeof(int))];
        struct cmsghdr align;
    } ctrl;
    memset(&ctrl, 0, sizeof(ctrl));
    struct msghdr msg;
    memset(&msg, 0, sizeof(msg));
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;
    msg.msg_control = ctrl.buf;
    msg.msg_controllen = sizeof(ctrl.buf);
    struct cmsghdr *cmsg = CMSG_FIRSTHDR(&msg);
    cmsg->cmsg_level = SOL_SOCKET;
    cmsg->cmsg_type = SCM_RIGHTS;
    cmsg->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(cmsg), &fd_to_send, sizeof(int));
    return sendmsg(sock, &msg, 0) == 1 ? 0 : -1;
}

static int recv_fd(int sock) {
    char dummy = 0;
    struct iovec iov = { .iov_base = &dummy, .iov_len = 1 };
    union {
        char buf[CMSG_SPACE(sizeof(int))];
        struct cmsghdr align;
    } ctrl;
    memset(&ctrl, 0, sizeof(ctrl));
    struct msghdr msg;
    memset(&msg, 0, sizeof(msg));
    msg.msg_iov = &iov;
    msg.msg_iovlen = 1;
    msg.msg_control = ctrl.buf;
    msg.msg_controllen = sizeof(ctrl.buf);
    if (recvmsg(sock, &msg, 0) != 1) {
        return -1;
    }
    struct cmsghdr *cmsg = CMSG_FIRSTHDR(&msg);
    if (!cmsg || cmsg->cmsg_level != SOL_SOCKET || cmsg->cmsg_type != SCM_RIGHTS) {
        return -1;
    }
    int fd = -1;
    memcpy(&fd, CMSG_DATA(cmsg), sizeof(int));
    return fd;
}

static void check_sync_fd_ready(int sfd) {
    struct pollfd pfd = { .fd = sfd, .events = POLLIN, .revents = 0 };
    CHECK(poll(&pfd, 1, 1000) == 1, "poll sync_file ready");
    CHECK((pfd.revents & POLLIN) != 0, "poll sync_file POLLIN");

    int kq = kqueue();
    CHECK(kq >= 0, "kqueue()");
    struct kevent kev, out;
    EV_SET(&kev, (uintptr_t)sfd, EVFILT_READ, EV_ADD | EV_ONESHOT, 0, 0, NULL);
    struct timespec ts = { .tv_sec = 1, .tv_nsec = 0 };
    int n = kevent(kq, &kev, 1, &out, 1, &ts);
    CHECK(n == 1 && out.filter == EVFILT_READ, "kevent EVFILT_READ on sync_file");
    close(kq);
}

int main(void) {
    char name0[64], name1[64], bus0[64], bus1[64], engines[256];

    /* 1. Discovery sysctls */
    CHECK(sysctl_u32("hw.dri.count") == 2, "hw.dri.count == 2");
    sysctl_str("hw.dri.0.name", name0, sizeof(name0));
    sysctl_str("hw.dri.1.name", name1, sizeof(name1));
    sysctl_str("hw.dri.0.busid", bus0, sizeof(bus0));
    sysctl_str("hw.dri.1.busid", bus1, sizeof(bus1));
    sysctl_str("hw.dri.engines", engines, sizeof(engines));
    CHECK(strcmp(name0, "simpledrm") == 0, "hw.dri.0.name == simpledrm");
    CHECK(strcmp(name1, "virtio_gpu") == 0, "hw.dri.1.name == virtio_gpu");
    CHECK(sysctl_u32("hw.dri.0.modesetting") == 1, "card0 modesetting");
    CHECK(sysctl_u32("hw.dri.1.modesetting") == 1, "card1 modesetting");
    CHECK(sysctl_u32("hw.dri.vt_master") == 1, "vt_master initially 1");
    printf("G_DISCOVERY_OK: card0=%s(%s) card1=%s(%s) engines=[%s]\n",
           name0, bus0, name1, bus1, engines);

    /* 2. G1: simpledrm (/dev/dri/card0), vt(4) hand-over, struct versioning, dumb+atomic */
    int card0 = open("/dev/dri/card0", O_RDWR | O_CLOEXEC);
    CHECK(card0 >= 0, "open /dev/dri/card0");
    CHECK(sysctl_u32("hw.dri.vt_master") == 0, "vt_master yielded on card0 open");
    CHECK(ioctl(card0, DRM_IOCTL_DROP_MASTER) == 0, "DROP_MASTER");
    CHECK(sysctl_u32("hw.dri.vt_master") == 1, "vt_master reclaimed on DROP_MASTER");
    CHECK(ioctl(card0, DRM_IOCTL_SET_MASTER) == 0, "SET_MASTER");
    CHECK(sysctl_u32("hw.dri.vt_master") == 0, "vt_master yielded on SET_MASTER");

    /* DRM struct versioning: short 16B VERSION struct works cleanly */
    struct drm_version_short vs;
    memset(&vs, 0, sizeof(vs));
    CHECK(ioctl(card0, DRM_IOCTL_VERSION_SHORT, &vs) == 0, "short DRM_IOCTL_VERSION");
    CHECK(vs.version_major >= 1, "short version major >= 1");

    char vname[32] = {0}, vdate[32] = {0}, vdesc[64] = {0};
    struct drm_version_uapi ver;
    memset(&ver, 0, sizeof(ver));
    ver.name_len = sizeof(vname) - 1;
    ver.name_ua = (uint64_t)(uintptr_t)vname;
    ver.date_len = sizeof(vdate) - 1;
    ver.date_ua = (uint64_t)(uintptr_t)vdate;
    ver.desc_len = sizeof(vdesc) - 1;
    ver.desc_ua = (uint64_t)(uintptr_t)vdesc;
    CHECK(ioctl(card0, DRM_IOCTL_VERSION, &ver) == 0, "card0 DRM_IOCTL_VERSION");
    CHECK(strcmp(vname, "simpledrm") == 0, "card0 version name == simpledrm");

    struct drm_get_cap_uapi cap = { .capability = DRM_CAP_DUMB_BUFFER, .value = 0 };
    CHECK(ioctl(card0, DRM_IOCTL_GET_CAP, &cap) == 0 && cap.value == 1, "card0 DUMB_BUFFER cap");
    cap.capability = DRM_CAP_ATOMIC;
    CHECK(ioctl(card0, DRM_IOCTL_GET_CAP, &cap) == 0 && cap.value == 1, "card0 ATOMIC cap");

    struct drm_mode_res_uapi res;
    memset(&res, 0, sizeof(res));
    CHECK(ioctl(card0, DRM_IOCTL_MODE_GETRESOURCES, &res) == 0, "card0 GETRESOURCES");
    CHECK(res.count_crtcs == 1 && res.mode_w >= 640 && res.mode_h >= 480, "card0 mode geometry");

    struct drm_mode_create_dumb_uapi dumb0;
    memset(&dumb0, 0, sizeof(dumb0));
    dumb0.width = 640;
    dumb0.height = 480;
    dumb0.bpp = 32;
    CHECK(ioctl(card0, DRM_IOCTL_MODE_CREATE_DUMB, &dumb0) == 0, "card0 CREATE_DUMB");
    CHECK(dumb0.handle > 0 && dumb0.pitch == 640 * 4 && dumb0.size >= 640 * 480 * 4, "dumb0 params");

    struct drm_mode_map_dumb_uapi map0 = { .handle = dumb0.handle, .pad = 0, .offset = 0 };
    CHECK(ioctl(card0, DRM_IOCTL_MODE_MAP_DUMB, &map0) == 0 && map0.offset != 0, "card0 MAP_DUMB");
    uint32_t *fb0_ptr = mmap(NULL, dumb0.size, PROT_READ | PROT_WRITE, MAP_SHARED, card0, (off_t)map0.offset);
    CHECK(fb0_ptr != MAP_FAILED, "mmap card0 dumb buffer");
    fb0_ptr[0] = 0x12345678U;
    fb0_ptr[1024] = 0xCAFEBABEU;

    struct drm_mode_fb_cmd2_uapi fb2;
    memset(&fb2, 0, sizeof(fb2));
    fb2.width = 640;
    fb2.height = 480;
    fb2.pixel_format = DRM_FMT_XRGB8888;
    fb2.handles[0] = dumb0.handle;
    fb2.pitches[0] = dumb0.pitch;
    CHECK(ioctl(card0, DRM_IOCTL_MODE_ADDFB2, &fb2) == 0 && fb2.fb_id >= 100, "card0 ADDFB2");

    /* Invalid crop (> fb width) must fail with EINVAL */
    struct drm_mode_atomic_uapi bad_at;
    memset(&bad_at, 0, sizeof(bad_at));
    bad_at.crtc_id = res.crtc_id;
    bad_at.fb_id = fb2.fb_id;
    bad_at.src_w = 641;
    bad_at.src_h = 480;
    bad_at.crtc_w = 640;
    bad_at.crtc_h = 480;
    bad_at.in_fence_fd = -1;
    CHECK(ioctl(card0, DRM_IOCTL_MODE_ATOMIC, &bad_at) == -1 && errno == EINVAL, "invalid crop rejected EINVAL");

    /* Valid TEST_ONLY and live ATOMIC commit */
    struct drm_mode_atomic_uapi at0;
    memset(&at0, 0, sizeof(at0));
    at0.flags = 1; /* TEST_ONLY */
    at0.crtc_id = res.crtc_id;
    at0.fb_id = fb2.fb_id;
    at0.src_w = 640;
    at0.src_h = 480;
    at0.crtc_w = 640;
    at0.crtc_h = 480;
    at0.in_fence_fd = -1;
    CHECK(ioctl(card0, DRM_IOCTL_MODE_ATOMIC, &at0) == 0, "card0 ATOMIC TEST_ONLY");
    if (at0.out_fence_fd >= 0) close(at0.out_fence_fd);

    at0.flags = 2; /* ALLOW_MODESET */
    at0.out_fence_fd = -1;
    CHECK(ioctl(card0, DRM_IOCTL_MODE_ATOMIC, &at0) == 0 && at0.out_fence_fd >= 0, "card0 ATOMIC live commit");
    check_sync_fd_ready(at0.out_fence_fd);
    close(at0.out_fence_fd);

    uint32_t rm_id = fb2.fb_id;
    CHECK(ioctl(card0, DRM_IOCTL_MODE_RMFB, &rm_id) == 0, "card0 RMFB");
    CHECK(munmap(fb0_ptr, dumb0.size) == 0, "munmap fb0");
    struct drm_mode_destroy_dumb_uapi dd0 = { .handle = dumb0.handle };
    CHECK(ioctl(card0, DRM_IOCTL_MODE_DESTROY_DUMB, &dd0) == 0, "card0 DESTROY_DUMB");
    printf("G1_SIMPLEDRM_OK: card0 VERSION/CAP/vt_master/DUMB/mmap/ADDFB2/ATOMIC verified\n");

    /* 3. G2: virtio_gpu (/dev/dri/card1 + /dev/dri/renderD129), PRIME dma-buf, SCM_RIGHTS, sync_file, syncobjs */
    int card1 = open("/dev/dri/card1", O_RDWR | O_CLOEXEC);
    CHECK(card1 >= 0, "open /dev/dri/card1");

    memset(vname, 0, sizeof(vname));
    memset(&ver, 0, sizeof(ver));
    ver.name_len = sizeof(vname) - 1;
    ver.name_ua = (uint64_t)(uintptr_t)vname;
    CHECK(ioctl(card1, DRM_IOCTL_VERSION, &ver) == 0, "card1 VERSION");
    CHECK(strcmp(vname, "virtio_gpu") == 0, "card1 name == virtio_gpu");

    cap.capability = DRM_CAP_PRIME;
    CHECK(ioctl(card1, DRM_IOCTL_GET_CAP, &cap) == 0 && cap.value == 3, "card1 PRIME cap");
    cap.capability = DRM_CAP_SYNCOBJ;
    CHECK(ioctl(card1, DRM_IOCTL_GET_CAP, &cap) == 0 && cap.value == 1, "card1 SYNCOBJ cap");
    cap.capability = DRM_CAP_SYNCOBJ_TIMELINE;
    CHECK(ioctl(card1, DRM_IOCTL_GET_CAP, &cap) == 0 && cap.value == 1, "card1 TIMELINE cap");

    struct virtgpu_getparam_uapi vgp = { .param = 1, .value = 0 };
    CHECK(ioctl(card1, DRM_IOCTL_VIRTGPU_GETPARAM, &vgp) == 0 && vgp.value == 1, "VIRTGPU_GETPARAM 3D/Venus");

    struct drm_mode_create_dumb_uapi dumb1;
    memset(&dumb1, 0, sizeof(dumb1));
    dumb1.width = 256;
    dumb1.height = 256;
    dumb1.bpp = 32;
    CHECK(ioctl(card1, DRM_IOCTL_MODE_CREATE_DUMB, &dumb1) == 0, "card1 CREATE_DUMB");

    struct drm_mode_map_dumb_uapi map1 = { .handle = dumb1.handle, .pad = 0, .offset = 0 };
    CHECK(ioctl(card1, DRM_IOCTL_MODE_MAP_DUMB, &map1) == 0, "card1 MAP_DUMB");
    uint32_t *g1_ptr = mmap(NULL, dumb1.size, PROT_READ | PROT_WRITE, MAP_SHARED, card1, (off_t)map1.offset);
    CHECK(g1_ptr != MAP_FAILED, "mmap card1 dumb buffer");
    g1_ptr[0] = 0x56424732U; /* "VBG2" */
    g1_ptr[7] = 0xAA55CC33U;

    /* Export PRIME dma-buf FD, fstat, zero-copy mmap, DMA_BUF_IOCTL_SYNC */
    struct drm_prime_handle_uapi ph = { .handle = dumb1.handle, .flags = O_CLOEXEC, .fd = -1 };
    CHECK(ioctl(card1, DRM_IOCTL_PRIME_HANDLE_TO_FD, &ph) == 0 && ph.fd >= 0, "PRIME_HANDLE_TO_FD");
    int dmabuf_fd = ph.fd;

    struct stat dst;
    CHECK(fstat(dmabuf_fd, &dst) == 0 && (uint64_t)dst.st_size == dumb1.size, "fstat dma-buf size");
    uint32_t *db_ptr = mmap(NULL, dumb1.size, PROT_READ | PROT_WRITE, MAP_SHARED, dmabuf_fd, 0);
    CHECK(db_ptr != MAP_FAILED, "mmap dma-buf FD");
    CHECK(db_ptr[0] == 0x56424732U && db_ptr[7] == 0xAA55CC33U, "zero-copy dma-buf matches GEM mmap");

    struct dmabuf_sync_uapi dbs = { .flags = 3ULL /* START|READ|WRITE */ };
    CHECK(ioctl(dmabuf_fd, DMA_BUF_IOCTL_SYNC, &dbs) == 0, "DMA_BUF_IOCTL_SYNC start");
    dbs.flags = 7ULL; /* END|READ|WRITE */
    CHECK(ioctl(dmabuf_fd, DMA_BUF_IOCTL_SYNC, &dbs) == 0, "DMA_BUF_IOCTL_SYNC end");

    /* Cross-process SCM_RIGHTS dma-buf FD passing + renderD129 PRIME_FD_TO_HANDLE + GPU submit */
    int sv[2];
    CHECK(socketpair(AF_UNIX, SOCK_STREAM, 0, sv) == 0, "socketpair AF_UNIX");
    pid_t pid = fork();
    CHECK(pid >= 0, "fork child");
    if (pid == 0) {
        close(sv[0]);
        int rfd = recv_fd(sv[1]);
        CHECK(rfd >= 0, "child recv_fd dma-buf");
        int rend = open("/dev/dri/renderD129", O_RDWR | O_CLOEXEC);
        CHECK(rend >= 0, "child open /dev/dri/renderD129");

        struct drm_prime_handle_uapi imp = { .handle = 0, .flags = 0, .fd = rfd };
        CHECK(ioctl(rend, DRM_IOCTL_PRIME_FD_TO_HANDLE, &imp) == 0 && imp.handle > 0, "child PRIME_FD_TO_HANDLE");

        uint32_t *cp = mmap(NULL, dumb1.size, PROT_READ | PROT_WRITE, MAP_SHARED, rfd, 0);
        CHECK(cp != MAP_FAILED, "child mmap dma-buf");
        CHECK(cp[0] == 0x56424732U && cp[7] == 0xAA55CC33U, "child saw parent zero-copy pattern");
        cp[1] = 0xC0DE5AFEU;

        struct drm_gpu_submit_uapi sub;
        memset(&sub, 0, sizeof(sub));
        sub.src_handle = imp.handle;
        sub.dst_handle = imp.handle;
        sub.frame_seq = 1;
        sub.in_sync_fd = -1;
        sub.out_sync_fd = -1;
        CHECK(ioctl(rend, DRM_IOCTL_GPU_SUBMIT, &sub) == 0 && sub.out_sync_fd >= 0, "child GPU_SUBMIT");
        check_sync_fd_ready(sub.out_sync_fd);
        close(sub.out_sync_fd);
        munmap(cp, dumb1.size);
        close(rend);
        close(rfd);
        close(sv[1]);
        _exit(0);
    }
    close(sv[1]);
    CHECK(send_fd(sv[0], dmabuf_fd) == 0, "parent send_fd dma-buf");
    int wst = 0;
    CHECK(waitpid(pid, &wst, 0) == pid && WIFEXITED(wst) && WEXITSTATUS(wst) == 0, "child exited 0");
    close(sv[0]);
    CHECK(g1_ptr[1] == 0xC0DE5AFEU && db_ptr[1] == 0xC0DE5AFEU, "parent observed child zero-copy write");

    /* sync_file SYNC_IOC_MERGE + SYNC_IOC_FILE_INFO + atomic commit with in_fence */
    struct drm_mode_fb_cmd2_uapi fb1;
    memset(&fb1, 0, sizeof(fb1));
    fb1.width = 256;
    fb1.height = 256;
    fb1.pixel_format = DRM_FMT_XRGB8888;
    fb1.handles[0] = dumb1.handle;
    fb1.pitches[0] = dumb1.pitch;
    CHECK(ioctl(card1, DRM_IOCTL_MODE_ADDFB2, &fb1) == 0, "card1 ADDFB2");

    struct drm_mode_atomic_uapi at1;
    memset(&at1, 0, sizeof(at1));
    at1.flags = 2;
    at1.crtc_id = 31;
    at1.fb_id = fb1.fb_id;
    at1.src_w = 256;
    at1.src_h = 256;
    at1.crtc_w = 256;
    at1.crtc_h = 256;
    at1.in_fence_fd = -1;
    at1.out_fence_fd = -1;
    CHECK(ioctl(card1, DRM_IOCTL_MODE_ATOMIC, &at1) == 0 && at1.out_fence_fd >= 0, "card1 ATOMIC #1");
    int sf1 = at1.out_fence_fd;

    at1.in_fence_fd = sf1;
    at1.out_fence_fd = -1;
    CHECK(ioctl(card1, DRM_IOCTL_MODE_ATOMIC, &at1) == 0 && at1.out_fence_fd >= 0, "card1 ATOMIC #2 with in_fence");
    int sf2 = at1.out_fence_fd;

    struct sync_merge_data_uapi sm;
    memset(&sm, 0, sizeof(sm));
    strcpy(sm.name, "g2_merged");
    sm.fd2 = sf2;
    sm.fence = -1;
    CHECK(ioctl(sf1, SYNC_IOC_MERGE, &sm) == 0 && sm.fence >= 0, "SYNC_IOC_MERGE");
    int sfm = sm.fence;
    check_sync_fd_ready(sfm);

    struct sync_fence_info_uapi leaves[4];
    memset(leaves, 0, sizeof(leaves));
    struct sync_file_info_uapi sfi;
    memset(&sfi, 0, sizeof(sfi));
    sfi.num_fences = 4;
    sfi.sync_fence_info = (uint64_t)(uintptr_t)leaves;
    CHECK(ioctl(sfm, SYNC_IOC_FILE_INFO, &sfi) == 0, "SYNC_IOC_FILE_INFO merged");
    CHECK(sfi.status == 1 && sfi.num_fences == 2, "merged sync_file status=1 num_fences=2");
    CHECK(leaves[0].status == 1 && leaves[1].status == 1, "merged leaf statuses signalled");
    close(sfm);
    close(sf2);
    close(sf1);

    /* Binary & Timeline DRM Syncobjs (including pending placeholder -> signal wakeup!) */
    struct drm_syncobj_create_uapi sc = { .handle = 0, .flags = 0 };
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_CREATE, &sc) == 0 && sc.handle > 0, "SYNCOBJ_CREATE unsignaled");
    uint32_t so1 = sc.handle;

    /* Export empty syncobj -> pending sync_file -> poll returns 0 -> SIGNAL -> poll returns POLLIN! */
    struct drm_syncobj_handle_uapi sh = { .handle = so1, .flags = 0, .fd = -1, .pad = 0 };
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_HANDLE_TO_FD, &sh) == 0 && sh.fd >= 0, "SYNCOBJ_HANDLE_TO_FD placeholder");
    struct pollfd p_pend = { .fd = sh.fd, .events = POLLIN, .revents = 0 };
    CHECK(poll(&p_pend, 1, 0) == 0, "placeholder syncobj starts PENDING");

    struct drm_syncobj_array_uapi sa = { .handles_ua = (uint64_t)(uintptr_t)&so1, .count_handles = 1, .pad = 0 };
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_SIGNAL, &sa) == 0, "SYNCOBJ_SIGNAL");
    check_sync_fd_ready(sh.fd);

    /* Import into second syncobj and wait */
    struct drm_syncobj_handle_uapi shim = { .handle = 0, .flags = 0, .fd = sh.fd, .pad = 0 };
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_FD_TO_HANDLE, &shim) == 0 && shim.handle > 0, "SYNCOBJ_FD_TO_HANDLE");
    uint32_t so2 = shim.handle;
    close(sh.fd);

    struct drm_syncobj_wait_uapi sw;
    memset(&sw, 0, sizeof(sw));
    sw.handles_ua = (uint64_t)(uintptr_t)&so2;
    sw.timeout_nsec = 1000000000LL;
    sw.count_handles = 1;
    sw.flags = 1;
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_WAIT, &sw) == 0, "SYNCOBJ_WAIT");

    /* Timeline signal (5 & 10) -> query (10) -> timeline wait (5) -> transfer -> reset -> destroy */
    uint32_t th[2] = { so1, so1 };
    uint64_t tp[2] = { 5ULL, 10ULL };
    struct drm_syncobj_timeline_array_uapi sta = {
        .handles_ua = (uint64_t)(uintptr_t)th,
        .points_ua = (uint64_t)(uintptr_t)tp,
        .count_handles = 2,
        .flags = 0,
    };
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_TIMELINE_SIGNAL, &sta) == 0, "SYNCOBJ_TIMELINE_SIGNAL");

    uint64_t qpt = 0;
    struct drm_syncobj_timeline_array_uapi sqa = {
        .handles_ua = (uint64_t)(uintptr_t)&so1,
        .points_ua = (uint64_t)(uintptr_t)&qpt,
        .count_handles = 1,
        .flags = 0,
    };
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_QUERY, &sqa) == 0 && qpt == 10ULL, "SYNCOBJ_QUERY == 10");

    uint64_t wpt = 5ULL;
    struct drm_syncobj_timeline_wait_uapi stw = {
        .handles_ua = (uint64_t)(uintptr_t)&so1,
        .points_ua = (uint64_t)(uintptr_t)&wpt,
        .timeout_nsec = 1000000000LL,
        .count_handles = 1,
        .flags = 1,
        .first_signaled = 0,
        .pad = 0,
    };
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_TIMELINE_WAIT, &stw) == 0, "SYNCOBJ_TIMELINE_WAIT");

    struct drm_syncobj_transfer_uapi stx = {
        .src_handle = so1, .dst_handle = so2, .src_point = 10ULL, .dst_point = 20ULL, .flags = 0, .pad = 0
    };
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_TRANSFER, &stx) == 0, "SYNCOBJ_TRANSFER");
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_RESET, &sa) == 0, "SYNCOBJ_RESET");
    sc.handle = so1;
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_DESTROY, &sc) == 0, "SYNCOBJ_DESTROY so1");
    sc.handle = so2;
    CHECK(ioctl(card1, DRM_IOCTL_SYNCOBJ_DESTROY, &sc) == 0, "SYNCOBJ_DESTROY so2");

    uint32_t rm1 = fb1.fb_id;
    CHECK(ioctl(card1, DRM_IOCTL_MODE_RMFB, &rm1) == 0, "card1 RMFB");
    CHECK(munmap(db_ptr, dumb1.size) == 0, "munmap dmabuf");
    CHECK(munmap(g1_ptr, dumb1.size) == 0, "munmap g1");
    close(dmabuf_fd);
    struct drm_mode_destroy_dumb_uapi dd1 = { .handle = dumb1.handle };
    CHECK(ioctl(card1, DRM_IOCTL_MODE_DESTROY_DUMB, &dd1) == 0, "card1 DESTROY_DUMB");
    printf("G2_VIRTIO_GPU_OK: PRIME dma-buf + SCM_RIGHTS zero-copy + sync_file + kqueue + syncobjs verified\n");

    /* 4. Seamless UEFI GOP hand-over (simpledrm retires cleanly -> card0 returns ENXIO) */
    const char *ho_owner = "virtio_gpu";
    CHECK(sysctlbyname("debug.vb.drm.handover", NULL, NULL, ho_owner, strlen(ho_owner)) == 0,
          "debug.vb.drm.handover");
    CHECK(sysctl_u32("hw.dri.fwfb_handed_over") == 1, "hw.dri.fwfb_handed_over == 1");
    CHECK(ioctl(card0, DRM_IOCTL_VERSION, &ver) == -1 && errno == ENXIO, "retired card0 returns ENXIO");
    CHECK(open("/dev/dri/card0", O_RDWR) == -1 && errno == ENOENT, "/dev/dri/card0 unpublished");
    close(card0);
    printf("G1_HANDOVER_OK: simpledrm retired cleanly without flicker\n");

    /* 5. Forced mid-stream virtio_gpu unbind with open FD -> ENXIO, ledger_rem==0, 0 leaks */
    const char *ub_name = "virtio_gpu";
    CHECK(sysctlbyname("debug.vb.drm.unbind", NULL, NULL, ub_name, strlen(ub_name)) == 0,
          "debug.vb.drm.unbind");
    CHECK(ioctl(card1, DRM_IOCTL_VERSION, &ver) == -1 && errno == ENXIO, "unbound card1 returns ENXIO");
    CHECK(open("/dev/dri/card1", O_RDWR) == -1 && errno == ENOENT, "/dev/dri/card1 unpublished");
    CHECK(open("/dev/dri/renderD129", O_RDWR) == -1 && errno == ENOENT, "/dev/dri/renderD129 unpublished");
    close(card1);

    uint32_t rem = sysctl_u32("hw.dri.last_unbind_ledger_rem");
    uint32_t act_buf = sysctl_u32("hw.dri.active_dmabufs");
    uint32_t act_f = sysctl_u32("hw.dri.active_fences");
    uint64_t handoffs = sysctl_u64("hw.dri.zero_copy_handoffs");
    uint64_t cp_bytes = sysctl_u64("hw.dri.cpu_copy_bytes");
    CHECK(rem == 0, "virtio_gpu forced unbind ledger_rem == 0");
    CHECK(act_buf == 0, "0 leaked dma-buf buffers");
    CHECK(act_f == 0, "0 leaked fences");
    CHECK(handoffs >= 3, "zero_copy_handoffs >= 3");
    CHECK(cp_bytes == 0, "cpu_copy_bytes == 0");

    printf("VB_G_DRM_TEST_OK (ledger_rem=%u active_dmabufs=%u active_fences=%u handoffs=%llu cpu_copy_bytes=%llu)\n",
           rem, act_buf, act_f, (unsigned long long)handoffs, (unsigned long long)cp_bytes);
    return 0;
}
