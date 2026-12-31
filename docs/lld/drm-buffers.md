# LLD: Engine Buffers, Linear Fences, `dma-buf`, `sync_file`, & `virtio-gpu` (`drm-buffers`)

*Milestone: Track G2. Triggers: **I** (cross-engine sharing interface), **C** (fence signalling & multi-buffer wound/wait concurrency).*

## 1. Purpose

Unify zero-copy buffer sharing (`EngineBuffer` / `dma-buf`), compile-time-checked completion synchronization (`Fence` / `linear struct FenceCompleter` / `sync_file` / DRM syncobjs), deadlock-free multi-buffer locking (`WwMutex`), and the zero-unsafe PCI `virtio-gpu` driver (2D + 3D/Venus) across all heterogeneous engines.

## 2. Vestra Types, Linear Handles, & Capability Discipline

### 2.1 Zero-Unsafe Layer 3 Primitives (`core.accel_buf`, `core.accel_fence`)

Both `packages/core/src/accel_buf.vst` and `packages/core/src/accel_fence.vst` contain **zero `RawMemory`/`Mmio`/`Asm`/`Extern` discharges**, building exclusively on `sync.SpinLock`, `core.mem_vmobj`, `core.exec_sched`, and `core.exec_platform`.

```vestra
public const BUF_BACKING_SYSTEM: UInt8 = 0       // pageable system RAM via core.mem_vmobj
public const BUF_BACKING_CONTIGUOUS: UInt8 = 1   // contiguous DMA scan-out buffer
public const BUF_BACKING_DEVICE_LOCAL: UInt8 = 2 // discrete VRAM (evictable)
public const BUF_BACKING_IMPORTED: UInt8 = 3     // cross-device dma-buf attachment

public const FENCE_PENDING: UInt8 = 0
public const FENCE_SIGNALLED: UInt8 = 1
public const FENCE_FAILED: UInt8 = 2
```

- **Compile-time fence-signalling rule (`FenceSignalCtx` + `@without(Sleepable)`):**
  - `public capability struct FenceSignalCtx` is only constructed by `withFenceSignalCtx(...)`, which carries `@without(exec_sched.Sleepable)`.
  - Attempting to acquire a `using exec_sched.Sleepable` resource or sleeping lock inside a fence-signalling path is a **compile error** (verified by `tests/probes/neg_sleep_in_fence.vst`).
- **Linear single-use completer (`linear struct FenceCompleter`):**
  - `fenceCreate(...)` returns `(fenceId: UInt32, completer: FenceCompleter)`.
  - Because `FenceCompleter` is `linear`, the compiler **forbids** dropping it along any return or `throw` path (verified by `tests/probes/neg_dropped_fence_completer.vst`).
  - Callers MUST consume it via `completer.signal()`, `completer.fail(err:)`, or `completer.cancel()` (which fails the fence with `ECANCELED`), guaranteeing downstream compositors and engines never hang on an abandoned fence.
- **Wound/Wait Mutex (`WwMutex` + `WwCtx`):**
  - Monotonically increasing acquisition tickets (`stamp`) resolve opposite-order multi-buffer lock contention cleanly: younger tickets receive `EDEADLK` ("wound"), unwind all held locks, and retry without deadlock.

## 3. First-Class Descriptors (`FILE_DMABUF` & `FILE_SYNC_FILE`)

Added directly to `vfs.fd` (`FILE_DRM = 21`, `FILE_DMABUF = 22`, `FILE_SYNC_FILE = 23`):
- **`FILE_DMABUF`:** Wraps a retained `EngineBuffer` handle (`auxId = bufId`).
  - Supports zero-copy `mmap(2)` directly over the buffer's `core.mem_vmobj` handle (`MAP_SHARED` maps the exact physical frames across processes with `cpu_copy_bytes == 0`), `fstat(2)` (reporting exact buffer size), `DMA_BUF_IOCTL_SYNC` (`'b'`, nr `0x00`), `SCM_RIGHTS` FD passing over `AF_UNIX` sockets (via `vfs.fd` fileId transfer + cycle GC), and Capsicum rights (`CAP_MMAP`, `CAP_FSTAT`, `CAP1_IOCTL`).
- **`FILE_SYNC_FILE`:** Wraps a retained `Fence` handle (`auxId = fenceId`).
  - Supports `poll(2)` / `select(2)` / `kqueue(2)` (`EVFILT_READ` immediately ready when `state != FENCE_PENDING`; `POLLERR` set if `FENCE_FAILED`), woken synchronously via `fenceSetIoNotifyCb(event.eventWakeAll)`.
  - Supports `SYNC_IOC_MERGE` (`'>'`, nr `0x03`, recursive merged fence tree) and `SYNC_IOC_FILE_INFO` (`'>'`, nr `0x04`, leaf fence status & timestamps), plus `SCM_RIGHTS` FD passing.
- **DRM Syncobjs:** Binary and timeline syncobjs (`SYNCOBJ_CREATE`, `DESTROY`, `HANDLE_TO_FD`, `FD_TO_HANDLE`, `WAIT`, `RESET`, `SIGNAL`, `TIMELINE_WAIT`, `QUERY`, `TRANSFER`).

## 4. Zero-Unsafe PCI `virtio-gpu` Driver (`drivers.virtio_gpu`)

- Strictly `forbid RawMemory, Mmio, Asm, Extern`.
- Matches PCI `0x1af4:0x1050` in `drivers.pci.pciProbeAll()`, creates a `Lease` with PCI bus isolation, allocates coherent DMA control/cursor queue buffers via `core.dma` (IOMMU-mapped via `DmaLoan` under `Lease`), probes VirtIO modern PCI capabilities (`COMMON_CFG`, `NOTIFY_CFG`, `ISR_CFG`, `DEVICE_CFG`), negotiates 2D + 3D/Venus features (`VIRTIO_GPU_F_VIRGL`, `VIRTIO_GPU_F_EDID`, `VIRTIO_GPU_F_CONTEXT_INIT`), and registers `/dev/dri/card1` + `/dev/dri/renderD129` (`"virtio_gpu"`).
- Exposes `DRM_IOCTL_VIRTGPU_GETPARAM` (2D + 3D/Venus), dumb buffers, PRIME `dma-buf`, atomic commits, GPU submissions, and clean lease-gated forced unbind (`ENXIO` on open FDs, `/dev/dri/*` unpublished, `ledger_rem == 0`).

## 5. Lock Ordering

- `RANK_WW_MUTEX (13)` < `RANK_ACCEL (25)` < `RANK_BUFFER (26)` < `RANK_GPU (35)` < `RANK_FENCE (38)` < `RANK_WCHAN (65)`.
- `Fence` locks (`RANK_FENCE`) never acquire `RANK_BUFFER` or `RANK_ACCEL` and never sleep.

## 6. Verification Plan

- Negative compiler probes: `tests/probes/neg_sleep_in_fence.vst` (`[forbidden-capability]`) and `tests/probes/neg_dropped_fence_completer.vst` (`[linear-not-consumed]`).
- Host unit tests & 50,000-iteration fuzz (`tests/host_g`): `FenceCore`, `WwLockCore`, VirtIO GPU wire validator, EDID, DP link, and KMS atomic check.
- Stateless concurrency models (`check/`):
  - Model 26 (`fence_abandon_nofreeze`): verifies abandoned completer fails fence with `ECANCELED` and wakes waiters (+ planted bug caught).
  - Model 27 (`ww_mutex_deadlock_free`): verifies opposite-order multi-buffer acquisition completes deadlock-free under wound/wait (+ planted bug caught).
- 3-ISA QEMU end-to-end verification (`./vb drmtest` on `amd64`, `arm64`, `riscv64`): `virtio_gpu` PCI attach, `PRIME_HANDLE_TO_FD`, zero-copy `mmap`, `AF_UNIX` `SCM_RIGHTS` FD passing to child process + `PRIME_FD_TO_HANDLE` on `renderD129`, `DMA_BUF_IOCTL_SYNC`, `SYNC_IOC_MERGE`, `SYNC_IOC_FILE_INFO`, `poll`/`kqueue` `EVFILT_READ` fence wakeup, binary + timeline syncobjs, and live forced `virtio_gpu` unbind (`ENXIO`, `ledger_rem == 0`, 0 leaked buffers/fences).

## 7. Non-Goals

- Discrete GPU VRAM eviction / TTM paging (deferred to Track G5 Radeon) and host-side Vulkan Venus command stream marshaling beyond capability negotiation and fence-backed submission.
