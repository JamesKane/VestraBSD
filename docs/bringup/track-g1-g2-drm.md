# Track G1–G2 Bring-Up & Verification Report: Native DRM Core, UEFI GOP `simpledrm`, Buffers, Linear Fences, `dma-buf`, `sync_file`, & `virtio-gpu`

*Completed: 2026-12-31 across `amd64`, `arm64`, and `riscv64`.*

## Summary

Track G1–G2 delivers VestraBSD's native, 100% zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`), strictly integer-only (`[build] nofp = true`) DRM core, UEFI GOP firmware framebuffer driver, unified engine buffers, compile-time-checked linear fences, wound/wait multi-buffer mutexes, first-class `dma-buf` and `sync_file` file descriptors, and PCI `virtio-gpu` (2D + 3D/Venus) driver with **zero new unsafe discharges** in `unsafe-audit.tsv` (5,016 new zero-unsafe LOC across Layers 2–6; 63,026 zero-unsafe LOC [77.0%] across 81,841 total kernel+check LOC, 0 `.S` files):

- **G1 (Native DRM Display Core & UEFI GOP `simpledrm` — [`docs/lld/drm-core.md`](../lld/drm-core.md)):**
  - Pure Layer 2 `packages/lib/accel` ([`accel.vst`](../../packages/lib/accel/src/accel.vst)): DRM FourCC pixel format lookup (`XRGB8888`, `ARGB8888`, `NV12`, `P010`, `YUYV`) with overflow-checked surface math, EDID 1.3/1.4 parser, DisplayPort 8b/10b link training calculator, pure KMS atomic commit validator (`kmsAtomicCheck`), pure fence & wound/wait cores, and VirtIO GPU wire response parser.
  - Zero-unsafe ABI UAPI contract in [`packages/contract/abi/src/drm_layouts.vst`](../../packages/contract/abi/src/drm_layouts.vst) (`abi.drm`): `@repr(C)` DRM, `dma-buf`, `sync_file`, and `virtio-gpu` payload structs with `comptime` size assertions.
  - Zero-unsafe Layer 4 [`accel_core.vst`](../../packages/drivers/bus/src/accel_core.vst) and [`fwfb.vst`](../../packages/drivers/bus/src/fwfb.vst) (`"simpledrm"`): attaches immediately at boot from `loader.efi` `BootInfo` UEFI GOP metadata (`1280x800 gop=yes` on `amd64`, `1920x1080 headless` fallback under `-display none` on `arm64`/`riscv64`), exposes `/dev/dri/card0`, supports `vt(4)` master hand-over (`SET_MASTER`/`DROP_MASTER`), atomic commits, and flicker-free seamless retirement (`accelDrmHandoverFwfb`).
  - Zero-unsafe Layer 5 [`packages/services/accel/src/accel_svc.vst`](../../packages/services/accel/src/accel_svc.vst) and Layer 6 [`packages/contract/syscall/src/drm_ops.vst`](../../packages/contract/syscall/src/drm_ops.vst): per-client GEM handle tables, framebuffer registry (`ADDFB2`/`RMFB`), versioned `'d'` ioctl dispatch (zero-extending shorter caller structs and bounding copy-out), `/dev/dri/{cardN,renderDN}` devfs nodes, and `hw.dri.*` discovery/telemetry sysctls.

- **G2 (Engine Buffers, Linear Fences, `dma-buf`, `sync_file`, & PCI `virtio-gpu` — [`docs/lld/drm-buffers.md`](../lld/drm-buffers.md)):**
  - Zero-unsafe Layer 3 [`packages/core/src/accel_fence.vst`](../../packages/core/src/accel_fence.vst) (`forbid RawMemory, Mmio, Asm, Extern`): `capability struct FenceSignalCtx` (statically excluding `Sleepable`), `linear struct FenceCompleter` (compile-time obligation to `.signal()`, `.fail(err:)`, or `.cancel()`), recursive merged fence trees (`fenceMerge`), `kqueue`/`poll` completion wakeup hook, and deadlock-free wound/wait `WwMutex`.
  - Zero-unsafe Layer 3 [`packages/core/src/accel_buf.vst`](../../packages/core/src/accel_buf.vst) (`forbid RawMemory, Mmio, Asm, Extern`): unified `EngineBuffer` backed by shared `core.mem_vmobj` objects with `WwMutex` reservation locking, zero-copy handoff accounting, and `cpu_copy_bytes == 0`.
  - First-class descriptors (`FILE_DRM`, `FILE_DMABUF`, `FILE_SYNC_FILE`) in `vfs.fd` + `svc_event.event` + `contract_syscall`: zero-copy `mmap(2)` on both DRM dumb handles and `dma-buf` FDs, `fstat(2)`, `DMA_BUF_IOCTL_SYNC`, `AF_UNIX` `SCM_RIGHTS` FD passing across processes, `SYNC_IOC_MERGE`, `SYNC_IOC_FILE_INFO`, `poll(2)`/`kqueue(2)` `EVFILT_READ` fence readiness, and binary + timeline DRM syncobjs.
  - Zero-unsafe Layer 4 PCI `virtio-gpu` driver ([`packages/drivers/bus/src/virtio_gpu.vst`](../../packages/drivers/bus/src/virtio_gpu.vst), `0x1af4:0x1050`): negotiates VirtIO 1.0 modern features (`VIRGL`, `EDID`, `CONTEXT_INIT`/Venus, `VIRTIO_F_ACCESS_PLATFORM`), allocates IOMMU-mapped coherent DMA rings (`MemView.forPci` under Intel VT-d / ARM SMMUv3), executes live `VIRTIO_GPU_CMD_GET_DISPLAY_INFO` over `controlq #0` (`ctrlq=ok` on all 3 ISAs!), exposes `/dev/dri/card1` + `/dev/dri/renderD129`, and supports lease-gated forced unbind (`ledger_rem=0`).

## Verification Results (2026-12-31)

| Check | Result |
|---|---|
| `./vb check` | PASS (39 kernel packages, exact 3-ISA `unsafe-audit.tsv` match — **0 new unsafe discharges**, 5/5 `.ko` impls at 0 unsafe, SPDX, `.S` placement, doc links, `forbid` ceilings) |
| `./vb probe` | PASS (**14/14 probes**, including Track G2 `neg_sleep_in_fence.vst` `[missing-capability]` and `neg_dropped_fence_completer.vst` `[linear-not-consumed]`) |
| `tests/host_g` (unit + 50k fuzz) | PASS (`accel_lib` FourCC, EDID 1.3/1.4, DP link math, KMS atomic validator, `FenceCore`, `WwLockCore`, VirtIO GPU wire parser + **50,000 fuzz iterations**, 0 panics) |
| `check/` stateless model checker | PASS (**27/27 clean models, 36/36 planted bugs caught**, including Models 26 `fence-abandon-nofreeze` & 27 `ww-mutex-deadlock-free`) |
| `./vb drmtest` (`amd64`) | PASS: `simpledrm` (`1280x800, gop=yes`), `virtio_gpu` (`card1/renderD129, 1280x800, iommu=yes [VT-d], ctrlq=ok`), `VB_G_DRM_TEST_OK (ledger_rem=0 active_dmabufs=0 active_fences=0 handoffs=4 cpu_copy_bytes=0)`, clean `halt -p` -> `VB_BOOT_OK` |
| `./vb drmtest` (`arm64`) | PASS: `simpledrm` (`1920x1080, headless`), `virtio_gpu` (`card1/renderD129, 1280x800, iommu=yes [SMMUv3], ctrlq=ok`), `VB_G_DRM_TEST_OK (ledger_rem=0 active_dmabufs=0 active_fences=0 handoffs=4 cpu_copy_bytes=0)`, clean `halt -p` -> `VB_BOOT_OK` |
| `./vb drmtest` (`riscv64`) | PASS: `simpledrm` (`1920x1080, headless`), `virtio_gpu` (`card1/renderD129, 1280x800, iommu=no, ctrlq=ok`), `VB_G_DRM_TEST_OK (ledger_rem=0 active_dmabufs=0 active_fences=0 handoffs=4 cpu_copy_bytes=0)`, clean `halt -p` -> `VB_BOOT_OK` |
| `./vb test` & regressions | PASS (380 ABI headers, 14/14 probes, all host suites, `check/` 27/27 & 36/36, `test_dump.py`, 9/9 negative build gates, plus `./vb avtest`/`./vb modtest`/`./vb metaltest` parity) |
