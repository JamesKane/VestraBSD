# LLD: Native Vestra DRM Core & Firmware Framebuffer (`drm-core`)

*Milestone: Track G1 (Charter D14 settled: Native Vestra DRM & GPU drivers). Triggers: **I** (shared display/GPU interface).*

## 1. Purpose

Provide a native, strictly zero-unsafe Vestra Direct Rendering Manager (DRM) core in Layer 5 (`packages/services/accel/`) and a UEFI GOP firmware framebuffer driver in Layer 4 (`packages/drivers/bus/src/fwfb.vst`), speaking FreeBSD's unmodified `/dev/dri` userland contract (`libdrm`, Mesa, Wayland/Xorg compositors) with zero LinuxKPI, zero `drm-kmod`, and zero unsafe discharges (Charter D11, D14).

## 2. Vestra Types, Packages, & `forbid` Ceilings

| Layer | Package / Module | `forbid` Ceiling | Role |
|---|---|---|---|
| L2 | `packages/lib/accel` (`accel_lib`) | `RawMemory, Mmio, Asm, Extern` | FourCC surface math, EDID 1.3/1.4 parser, DP link calculator, pure KMS atomic validator, fence/WW cores, VirtIO GPU wire validation |
| L6 ABI | `packages/contract/abi` (`abi.drm`) | `RawMemory, Mmio, Asm, Extern` | `@repr(C)` DRM / `dma-buf` / `sync_file` UAPI structs & ioctl command constants with `comptime` layout checks |
| L4 | `packages/drivers/bus` (`drivers.accel_core`, `drivers.fwfb`) | `RawMemory, Mmio, Asm, Extern` | DRM device registry, minor allocation, `vt(4)` master hand-over, seamless GOP retirement, UEFI GOP `simpledrm` driver |
| L5 | `packages/services/accel` (`svc_accel.accel_svc`) | `RawMemory, Mmio, Asm, Extern` | Per-client GEM handle tables, FB registry (`ADDFB2`/`RMFB`), syncobj & timeline tables, atomic commit dispatch |
| L6 | `packages/contract/syscall` (`contract_syscall.drm_ops`) | `RawMemory, Mmio, Asm, Extern` | Versioned `'d'`/`'b'`/`'>'` ioctl decode/encode, `mmap(2)` & `fstat(2)` glue, `hw.dri.*` sysctls, `/dev/dri/*` publication |

Key value types (`packages/drivers/bus/src/accel_core.vst`, `packages/lib/accel/src/accel.vst`):
- `DRM_DEV_FWFB = 0`, `DRM_DEV_VIRTIO_GPU = 1`, `DRM_DEV_DISPLAY = 2`, `DRM_DEV_RENDER = 3`
- `DRM_CONN_CONNECTED = 1`, `DRM_CONN_DISCONNECTED = 2`, `DRM_CONN_UNKNOWN = 3`
- `DRM_PLANE_OVERLAY = 0`, `DRM_PLANE_PRIMARY = 1`, `DRM_PLANE_CURSOR = 2`
- `KmsAtomicReq`, `KmsCrtcReq`, `KmsPlaneReq`: validated purely by `accel_lib.kmsAtomicCheck(req) throws(errno.Errno)` prior to any driver commit callback.

## 3. Public Interface & Userland Contract

- **devfs nodes:** `/dev/dri/cardN` (`DEV_DRM_CARD`, mode `0660`) and `/dev/dri/renderD<128+N>` (`DEV_DRM_RENDER`, mode `0666`) dynamically published/unpublished by `vfs.vnode.{vfsPublishDrmDev, vfsUnpublishDrmDev}`.
- **Ioctl versioning (`'d'` group):** Shorter user structs are zero-extended on copy-in; copy-out is bounded to `min(userLen, kernelLen)` so older and newer `libdrm` binaries interoperate safely.
- **Core ioctls:** `DRM_IOCTL_VERSION`, `DRM_IOCTL_GET_CAP` (`DUMB_BUFFER`, `PRIME`, `SYNCOBJ`, `SYNCOBJ_TIMELINE`, `ATOMIC`), `DRM_IOCTL_SET_MASTER`, `DRM_IOCTL_DROP_MASTER`, `DRM_IOCTL_MODE_GETRESOURCES`, `DRM_IOCTL_MODE_GETCRTC`, `DRM_IOCTL_MODE_GETCONNECTOR`, `DRM_IOCTL_MODE_CREATE_DUMB`, `DRM_IOCTL_MODE_MAP_DUMB`, `DRM_IOCTL_MODE_DESTROY_DUMB`, `DRM_IOCTL_MODE_ADDFB2`, `DRM_IOCTL_MODE_RMFB`, `DRM_IOCTL_MODE_ATOMIC`.
- **`vt(4)` hand-over:** Opening a primary `/dev/dri/cardN` or calling `SET_MASTER` yields `vt(4)` master ownership (`hw.dri.vt_master = 0`); calling `DROP_MASTER` or closing the last card client reclaims `vt(4)` (`hw.dri.vt_master = 1`).
- **Seamless UEFI GOP hand-over:** `drivers.fwfb` attaches immediately at boot from `BootInfo` GOP metadata (`simpledrm` on `card0`). When a native display driver adopts scan-out, `accel_core.accelDrmHandoverFwfb(newOwner)` retires `simpledrm` cleanly without flicker and ends its lease.
- **Discovery sysctls:** `hw.dri.count`, `hw.dri.<N>.name`, `hw.dri.<N>.busid`, `hw.dri.<N>.modesetting`, `hw.dri.vt_master`, `hw.dri.fwfb_handed_over`, `hw.dri.engines`.

## 4. Ownership, Lifetimes, & Lock Ordering

- WITNESS lock ranks (`foundation.sync`):
  - `RANK_WW_MUTEX = 13` < `RANK_VFS = 14` < `RANK_FD = 16` < `RANK_ACCEL = 25` < `RANK_BUFFER = 26` < `RANK_GPU = 35` < `RANK_FENCE = 38` < `RANK_WCHAN = 65`.
- Every DRM device runs under a `core.lease` lease (`leaseCreate` -> `leaseMarkLive`). Unbinding closes the lease gate (`leaseEnter` returns `ENXIO`), revokes `/dev/dri/*` publication, drains in-flight commits, and asserts `ledger_rem == 0`.
- Per-client GEM handles, FBs, and syncobjs are refcounted handles (`bufRetain`/`bufRelease`, `fenceRetain`/`fenceRelease`) released deterministically when the `FILE_DRM` description closes.

## 5. Failure Handling

- Every validation failure uses typed `throws(errno.Errno)`: invalid FourCC/dimensions/crop/CRTC/scaling (`EINVAL` / `ERANGE`), arithmetic overflow (`EOVERFLOW`), unknown handle/FB (`ENOENT`), unbound device (`ENXIO`), unsupported op (`EOPNOTSUPP` / `ENOTTY`).
- Failed atomic commits never alter the active scan-out state or leak buffer/fence references.

## 6. Verification Plan

- Host tests & 50,000-iteration fuzz (`tests/host_g`): FourCC overflow checks, EDID 1.3/1.4 parser, DP link math, and `kmsAtomicCheck`.
- 3-ISA QEMU verification (`./vb drmtest` on `amd64`, `arm64`, `riscv64`): `/dev/dri/card0` (`simpledrm`) discovery, `VERSION`, `GET_CAP`, `SET_MASTER`/`DROP_MASTER` `vt(4)` hand-over, `CREATE_DUMB`/`MAP_DUMB`/`mmap`/`ADDFB2`/`ATOMIC`, and seamless GOP hand-over.

## 7. Non-Goals

- Legacy pre-atomic DRI1/UMS ioctls and LinuxKPI / `drm-kmod` compatibility shims.
