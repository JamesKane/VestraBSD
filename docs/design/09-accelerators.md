# 09 GPU, NPU, display and media

**Purpose.** Drive graphics, neural, video, and display engines with zero-copy buffer sharing, `linear` fence completion, and unified power/thermal management, speaking FreeBSD's unmodified DRM userland contract.

## Direction

**Unmodified libdrm and Mesa over `/dev/dri`, backed by a native Vestra DRM core and native zero-unsafe Vestra drivers — zero LinuxKPI, zero `drm-kmod`** (charter D11, D14).

This follows the proven architecture of `../AbyssBSD-v2` and `../ModernBSD`: keep the MIT-licensed DRM user-space ABI intact so Mesa (`panvk`, Turnip, RADV, Iris, Venus) and FreeBSD's compositors run unmodified, while writing the kernel core and drivers cleanly against our own L3 memory, power, fence, and lease primitives under `forbid RawMemory, Mmio, Asm, Extern`.

## The contract

- **FreeBSD ioctl encoding:** `<sys/ioccom.h>` direction/size encoding decoded in L6.
- **DRM struct versioning:** shorter caller structs zero-extended; longer structs truncated (with zero-tail validation where required).
- **Driver names:** Linux DRM names (`virtio_gpu`, `panthor`, `amdgpu`, `msm`, `i915`) in `DRM_IOCTL_VERSION` so Mesa selects the right userspace driver.
- **FreeBSD discovery:** `hw.dri.*` and `dev.drm.*` sysctls, `/dev/dri/cardN` and `renderD<128+N>` owned by `root:video` (`0660`), and `devd` hot-plug events matching `drm-kmod`.
- **Two first-class descriptor types:** shared buffers (`dma-buf`) and sync files (`sync_file`), passing over UNIX sockets, mappable, and watchable via `kqueue`, respecting Capsicum capability mode and jails.
- **MIT UAPI headers:** imported verbatim into `packages/contract/abi/freebsd/` with generated `@repr(C)` Vestra bindings and `comptime` layout assertions.

## Layering

```text
 userland   Mesa · libdrm · compositors
 ─────────────────────────────────────────────────────────────────────────────
 L6         /dev/dri/cardN, renderDN · dma-buf & sync-file descriptors
 ─────────────────────────────────────────────────────────────────────────────
 L5  accel  ioctl dispatch · GEM handles · buffer sharing · syncobjs
            render class: queues, dependencies, timeouts, resets
            display class: CRTCs, planes, encoders, connectors, atomic commit
            fences · reservations · wound/wait multi-buffer locks
            (forbid RawMemory, Mmio, Asm, Extern)
 ─────────────────────────────────────────────────────────────────────────────
 L4         firmware fb · virtio-gpu · Sky1 display · panthor · Radeon · msm · i915 · nova
            pure Vestra lib/* helpers: EDID · DP link training · pixel formats · atomic check
            (forbid RawMemory, Mmio, Asm, Extern)
 ─────────────────────────────────────────────────────────────────────────────
 L3         engines & fences [05] · islands & budgets [04] · buffers & views [06] · leases [07]
```

## Memory and buffers

One `Buffer` object backs GEM handles, dma-bufs, scan-out surfaces, and compute buffers:

```vestra
module services.accel
forbid RawMemory, Mmio, Asm, Extern

public enum BufferBacking {
    case system         // pageable system RAM
    case contiguous     // physically contiguous (non-IOMMU scan-out / firmware)
    case deviceLocal    // discrete GPU VRAM, evictable to .system
    case imported       // cross-device dma-buf attachment
}
```

- **Per-buffer coherence & typestate cleanliness:** explicit cache sync at CPU↔device handoff (`DirtyBuffer` → `clean(sink DirtyBuffer) -> CleanBuffer`, closing Sky1 hazard E09) for non-snooping ARM64/RV64 engines, zero-cost on coherent x86-64.
- **Device address spaces** live in L3 Memory: GPU drivers provide page-table format descriptors as data and never manipulate raw physical addresses directly.
- **Reclaim safety:** page-table allocations for bind occur *before* entering the fence-signalling context.

## Synchronization and the signalling rule

- **Linear fence completer (`linear struct FenceCompleter`):** must be consumed **exactly once** by `sink func signal()` or `sink func fail(_ err: Errno)` on every control-flow path. Unlike C/Rust drop-based patterns, abandoning a published fence is a **compile error**, so downstream engines or compositors can never hang on a forgotten fence.
- **Compile-time signalling discipline:** code between publishing a fence and signalling it runs under `using FenceSignalCtx` and `@without(Sleepable, Alloc)` (`SPEC.md` §8.5), making it a **compile error** to take a sleeping lock or allocate memory on the fence-signalling path — eliminating the #1 GPU kernel deadlock class.
- **Multi-buffer submission:** uses L3's wound/wait mutex (`WwMutex`) so arbitrary buffer sets lock cleanly without lock-order inversion.

## Display and firmware hand-over

- One unified **atomic commit** path validated by pure zero-unsafe `packages/lib/` check code tested on the host.
- Multi-device display pipelines (e.g. Sky1 DPU + DP TX + USB-C PHY + panel + backlight) aggregate via machine-graph link edges; the aggregate node appears when all components are ready and tears down first if any member detaches.
- **Seamless boot:** early console draws on UEFI GOP → firmware framebuffer driver exposes `/dev/dri/card0` immediately → native display driver adopts the active scan-out mode without flicker and detaches the firmware fb → `vt(4)` yields to display master and reclaims on panic.

## Driver bring-up order

1. **Firmware framebuffer** (QEMU + every UEFI machine) — proves DRM core, handles, display commit, and console hand-over.
2. **virtio-gpu** (2D then 3D/Venus in QEMU) — proves fences, syncobjs, dma-bufs, submission, and Vulkan in emulation.
3. **Sky1 display chain** (Orange Pi 6 Plus) — first real hardware display.
4. **`panthor` (Mali-G720)** (Orange Pi 6 Plus) — firmware scheduling, GPU MMU, complex SCMI power/thermal graph.
5. **Radeon RDNA2** (X870E iGPU, Z690 RX 6700 XT) & **Southern Islands** (Mac Pro 6,1 dual FirePro D700 thermal stress test).
6. **Intel Gen 9.5 (`i915`)** (OptiPlex 3060 UHD 630, ported from AbyssBSD-v2's MIT driver).
7. **Adreno 690 (`msm`) + MDSS** (Dragon Q8B).
8. **NVIDIA Ada (RTX 4070) then Blackwell (RTX 5070 Ti)** — native clean-room driver written strictly from `../chinese-wall/specs/nvidia-nova` (D15); firmware framebuffer until ready.

## Video codecs and NPUs

Share `Buffer`, `Fence`, islands, and thermal budgets with GPUs. Their userspace contract is decided in M8's `media-interface` LLD after surveying FreeBSD's media ports.
