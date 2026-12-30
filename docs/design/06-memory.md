# 06 Memory

**Purpose.** Own physical frames, virtual address spaces, kernel slab/zone allocation, and device DMA memory views, enforcing frame ownership and DMA loan lifetimes with Vestra's `linear` types.

## What it replaces

FreeBSD's Mach-derived VM (`vm_map`, `vm_object` shadow chains, pagers, page daemon, superpages, UMA, `bus_dma`) is fast and battle-tested. We keep its concepts and userland-visible behaviour while modernizing four structural weaknesses:

| FreeBSD | VestraBSD (Vestra) |
|---|---|
| Separate multi-thousand-line `pmap.c` per ISA | One shared page-table walker in L3 over L1's narrow `arch.mmu` protocol/interface |
| Page state scattered across bitflags and queue pointers under multiple locks | Explicit algebraic `enum FrameState` with single-lock transition methods |
| `bus_dma` tags/maps built per driver with port-specific coherence quirks | Graph-defined `MemView` per device; one typed `linear struct DmaLoan` API |
| DMA pages can be freed while rogue hardware still writes to them | `.lent` and `.quarantined` states tied to `linear struct DmaLoan` and device leases ([07](07-lifetimes.md)) |

## Physical frames

Each 4 KiB physical page has a compact, fixed-size `Frame` record (size verified by `comptime { assert(Type.of(Frame).size <= ...) }`):

```vestra
module core.mem

public enum FrameState {
    case free
    case kernel
    case object(obj: VmObjectId, pageIndex: UInt64)
    case pageTable
    case lent(lease: LeaseId)       // mapped to an active device DmaLoan
    case quarantined(lease: LeaseId) // device could not be proven stopped
    case reserved                    // firmware / EFI reserved
}
```

- **NUMA domains** preserved for `cpuset(2)` domain policies.
- **Superpages** (2 MiB, 1 GiB) supported via reservation and promotion.
- **DMA safety:** frames in `.lent` never return to the free buddy lists until their `DmaLoan` is retired and the device's lease/IOMMU guarantees no further DMA writes.

## Address spaces

Preserves FreeBSD's observable VM semantics (`mmap`, `fork`, `minherit`, `mlock`, `madvise`, `procstat -v`):

- An address space (`VmSpace`) holds an ordered map (`lib.maps`) of `MapEntry` ranges referencing a `VmObject`, offset, current/max protections, and inheritance.
- `VmObject` uses an algebraic `enum VmBacking` (`.anon`, `.vnode`, `.device`, `.phys`, `.shadow`).
- Page tables act as a rebuildable hardware cache of the map/object truth, enabling clean revocation during device detach or power-down.
- **Strong address types:** `PhysAddr`, `KernVAddr`, `UserVAddr`, and `BusAddr` are distinct single-field structs that never implicitly convert. User ranges validate once at L6 into `UserSpan` / `UserMutSpan` and are touched exclusively through `arch.uaccess.copyIn` / `copyOut`.
- **Strict W^X** in the kernel. Userland honours `procctl(2)` and `kern.elf64.*` ASLR/WX controls as on stock.

## Reclaim and swap

- Active, inactive, and laundry queues plus swap behave as stock (`vm.stats.*`, `vm.vmtotal`, `swapinfo`, OOM killer, `mlock` guarantees).
- Kernel caches (vnodes, page cache, future ZFS cache) register a `protocol Shrinker` callback that returns reclaimed page counts directly to the page daemon.

## Kernel allocation

- **UMA-style zone allocator (`Zone[T]`):** per-type slab zones with per-CPU magazines, backed by the frame allocator. `vmstat -z` and `vmstat -m` project zone stats via `sysctl`.
- **No silent allocation flags:** `zone.allocWait() using Sleepable throws(Errno) -> ...` requires `Sleepable` (compile error from IRQ/spinlock/epoch/fence-signal); `zone.allocNoWait() throws(Errno) -> ...` works anywhere and returns `Result` (cannot be silently ignored).
- **Region arenas (`Arena`):** bump allocators using `@disjoint` (`SPEC.md` §12.5) for scoped graph/parser allocations with zero per-object free cost.
- **Guard pages & stack probing:** guard pages bracket every 16 KiB kernel stack, paired with `vestrac`'s inline stack probing (`SPEC.md` §9.1) so stack overflow faults cleanly immediately with the thread name.
- **Deterministic fault injection:** test builds can fail the *N*-th allocation site on a schedule to test every error-unwinding path ([14](14-verification.md)).

## Device memory views and `linear struct DmaLoan`

Every block's memory view (`MemView`) comes from the machine graph (and board corrections) with four properties: translation (none / fixed offset / IOMMU domain), address width (32-bit, 40-bit, full), cache coherence, and isolation.

```vestra
public enum DmaDir: UInt8 {
    case toDevice      = 0
    case fromDevice    = 1
    case bidirectional = 2
}

public linear struct DmaLoan {
    private let lease: LeaseId
    private let busAddr: BusAddr
    private let byteLen: UInt64
    private let dir: DmaDir
    private let buffer: DmaBuffer

    public func deviceAddress() -> BusAddr { self.busAddr }
    public func length() -> UInt64 { self.byteLen }

    // Only exit: syncs caches, unmaps IOMMU/bounce, returns clean DmaBuffer
    public sink func retire() -> DmaBuffer {
        let DmaLoan(lease: l, busAddr: a, byteLen: n, dir: d, buffer: buf) = self
        unmapAndSync(l, a, n, d)
        buf
    }
}

public func dmaMap(
    _ lease: Lease,
    _ buf: sink DmaBuffer,
    dir: DmaDir
) using Sleepable throws(Errno) -> DmaLoan
```

- **Eliminates Sky1 hazards E07 & E08 at compile time:** moving `buf` (`sink`) into `dmaMap` ends the driver's access to the buffer while hardware owns it; `DmaLoan` is `linear`, so it can never be dropped unretired on any error or teardown path; and tables of in-flight transfers (`[N]DmaLoan?`) drain cleanly via `for slot in sink ring { if let loan = sink slot { _ = loan.retire() } }` (`SPEC.md` §5.5).
- **Mandatory direction:** prevents missed cache flushes/invalidations on non-coherent ARM64/RV64 SoCs.
- **Bounce buffers & IOMMU:** transparent to drivers when physical memory lies outside the device's reach or lacks IOMMU isolation. With an IOMMU (VT-d, AMD-Vi, SMMUv3, RISC-V IOMMU), each lease owns an isolated domain torn down before lent frames return.

## Shared engine buffers

One `Buffer` object backs GPU, display, video codec, NPU, and zero-copy network transfers: a `VmObject`, pixel/data format metadata, and fence reservation list ([09](09-accelerators.md)).
