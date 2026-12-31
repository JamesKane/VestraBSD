# LLD: Hardware Video Codec & NPU Interface (`media-interface`)

*Milestone: M8 (Heterogeneous proof). Triggers: **I** (shared userspace ABI for hardware video codecs and NPUs across Sky1, Qualcomm, and RISC-V boards).*

## 1. Purpose

Define VestraBSD's clean, BSD-2-Clause, zero-unsafe, zero-copy userspace interface for hardware video codecs (`/dev/media/vpu0`) and neural processing units (`/dev/accel/npu0`), sharing `core.accel_buf` (`dma-buf`), `core.accel_fence` (`sync_file`), linear `power_islands.PowerHold` tokens, and the unified Layer 3 `soc-package` thermal budget (`core.power_thermal`) with Mali-G720 and the Sky1 Display DPU.

## 2. Vestra Types, Packages, & `forbid` Ceilings

| Layer | Package / Module | `forbid` Ceiling | Role |
|---|---|---|---|
| L2 | `packages/lib/accel` (`accel_lib`) | `RawMemory, Mmio, Asm, Extern` | `mediaValidateDecode`, `npuValidateJob`, `heteroEvalQos` (integer-only thermal QoS tiering) |
| L6 ABI | `packages/contract/abi` (`abi.drm`) | `RawMemory, Mmio, Asm, Extern` | `@repr(C)` `MediaCaps`, `MediaDecodeReq`, `NpuCaps`, `NpuJobReq` & `'M'`/`'N'` ioctl numbers with `comptime` size assertions |
| L4 | `packages/drivers/bus` (`drivers.sky1_media`) | `RawMemory, Mmio, Asm, Extern` | Zero-unsafe Sky1 Linlon VPU (`/dev/media/vpu0`, `vpu-linlon` island) and Zhouyi NPU (`/dev/accel/npu0`, `npu-zhouyi` island) |
| L5 | `packages/services/vfs` (`vfs.{fd,vnode}`) | `RawMemory, Mmio, Asm, Extern` | `DEV_MEDIA_VPU`, `DEV_ACCEL_NPU`, `FILE_MEDIA`, `FILE_NPU`, dynamic `/dev/media/*` & `/dev/accel/*` publication |
| L6 | `packages/contract/syscall` (`contract_syscall.{drm_ops,io_ops,sysctl}`) | `RawMemory, Mmio, Asm, Extern` | `'M'`/`'N'` ioctl decode/encode, Capsicum `CAP1_IOCTL` checks, `hw.dri.{vpu_frames,npu_jobs}` telemetry |

## 3. Userspace ABI (`abi.drm`)

- **Device nodes:** `/dev/media/vpu0` (`mode 0666`) and `/dev/accel/npu0` (`mode 0666`).
- **Codec IDs:** `CODEC_H264 = 1`, `CODEC_HEVC = 2`, `CODEC_AV1 = 3`, `CODEC_VP9 = 4`.
- **Thermal QoS tiers:** `QOS_NOMINAL = 0`, `QOS_PACED = 1`, `QOS_DEGRADED = 2`, `QOS_EMERGENCY_CLAMP = 3`.
- **Ioctls (`<sys/ioccom.h>`):**
  - `VB_MEDIA_IOC_QUERY_CAPS` (`_IOR('M', 1, MediaCaps)`, 64 bytes)
  - `VB_MEDIA_IOC_SUBMIT_DECODE` (`_IOWR('M', 2, MediaDecodeReq)`, 56 bytes)
  - `VB_ACCEL_IOC_QUERY_CAPS` (`_IOR('N', 1, NpuCaps)`, 56 bytes)
  - `VB_ACCEL_IOC_SUBMIT_JOB` (`_IOWR('N', 2, NpuJobReq)`, 32 bytes)

## 4. Zero-Copy Multi-Engine Pipeline Under One Thermal Budget

1. Userland allocates `bitstream_buf`, `decoded_buf`, and `scanout_buf` once (exported as `dma-buf` FDs).
2. **Stage 1 (VPU):** `SUBMIT_DECODE(bitstream_fd -> decoded_fd)` enters the `sky1-vpu` lease gate, holds `vpu-linlon` (`linear struct PowerHold`), reports VPU demand to `soc-package` thermal budget via `power_thermal.thermalSetEngineDemand`, validates decode parameters via `accel_lib.mediaValidateDecode`, writes decoded surface metadata directly into `decoded_buf` (`cpu_copy_bytes == 0`), and returns `vpu_fence_fd`.
3. **Stage 2 (GPU):** Mali-G720 (`renderD128`) composites `decoded_fd -> scanout_fd` waiting on `vpu_fence_fd`, holding `gpu-mali`, reporting GPU demand to `soc-package`, locking both buffers with `WwMutex`, and returning `gpu_fence_fd`.
4. **Stage 3 (Display):** Sky1 DPU (`card0`) runs `DRM_IOCTL_MODE_ATOMIC` waiting on `gpu_fence_fd`, holding `display-dpu`, latching `scanout_buf` zero-copy, and returning `disp_fence_fd` (watched via `kqueue` `EVFILT_READ`).
5. **Thermal Budget Coupling:** All engines (`cpu-perf`, `cpu-eff`, `gpu-mali`, `npu-zhouyi`, `vpu-linlon`) share one `soc-package` cooling envelope (`allocated_mw <= group_budget_mw`). When `group_budget_mw` drops, `accel_lib.heteroEvalQos` smoothly transitions `QOS_NOMINAL -> QOS_PACED -> QOS_DEGRADED` across VPU, GPU, and NPU without frame errors or deadlocks.
6. **Mid-Stream Unbind:** Ending any single engine's `core.lease` closes its gate (`ENXIO`), fails in-flight fences cleanly, releases its `PowerHold`, empties its lease ledger (`ledger_rem == 0`), and leaves sibling engines operational.

## 5. Failure Handling & Lifetimes

- Every job consumes its `linear struct FenceCompleter` and `linear struct PowerHold` on every normal or error exit (enforced at compile time by `vestrac`).
- Invalid codecs, zero/oversized dimensions, out-of-bounds bitstream/tensor sizes, or wrong FD types throw `EINVAL`/`EBADF`; unbound engines return `ENXIO`.

## 6. Verification Plan

- Host tests & 50k fuzz (`tests/host_g`): `mediaValidateDecode`, `npuValidateJob`, `heteroEvalQos`.
- `check/` Model 32 (`hetero_midstream_unbind`): proves mid-stream single-engine unbind fails pending fences cleanly with zero fence leaks (+ planted bug caught).
- 3-ISA QEMU `./vb heterotest`: 12-frame VPU -> Mali GPU -> Sky1 Display zero-copy pipeline (`cpu_copy_bytes == 0`) + Zhouyi NPU inference, tight thermal budget (`5000 mW` @ 83°C, `allocated_mw <= budget_mw`, QoS degradation), idle break-even island power-down, and live mid-stream unbind of `vpu`, `gpu`, `disp` (`ENXIO`, `ledger_rem == 0`, `active_dmabufs == 0`, `active_fences == 0`).

## 7. Non-Goals

- Video encode (`VPU_ENCODE`) and camera ISP pipelines (future extensions on `/dev/media/*`).
