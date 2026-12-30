# LLD: `kernel-memory`

*Accepted (2026-12-30). Milestone M1. High-level design: [06 Memory](../design/06-memory.md).*

**Purpose.** Manage physical memory frames, W^X kernel virtual mappings, cross-CPU TLB shootdowns, and Bonwick-Adams per-CPU dual-magazine slab zones across all CPUs and interrupt contexts. Algorithmic cores (`boot_memory`, `buddy`, `walker`, `shootdown`, `zone`) live in zero-unsafe `packages/lib/mem/` (`forbid RawMemory, Mmio, Asm, Extern`) so they compile and run natively on the host for unit tests and stateless model checking (`check/`).

## Package split & unsafe ceiling

| Module | Package | Unsafe? | Responsibility |
|---|---|---|---|
| `lib.mmu` | `packages/lib/mmu` | **Forbidden** | 3-ISA PTE encode/decode (`amd64`, `arm64`, `riscv64`) |
| `lib.mem.boot_memory` | `packages/lib/mem` | **Forbidden** | Clean/merge EFI memory map, subtract kernel/FDT reservations, carve boot runs |
| `lib.mem.buddy` | `packages/lib/mem` | **Forbidden** | Order 0–12 (4 KiB–16 MiB) buddy allocator over caller-supplied node array |
| `lib.mem.walker` | `packages/lib/mem` | **Forbidden** | Generic page-table `map`/`unmap`/`lookup` over `lib.mmu.MmuLayout` and `protocol PtOps` |
| `lib.mem.shootdown` | `packages/lib/mem` | **Forbidden** | Lockless pending-bitmask IPI shootdown protocol over `protocol ShootdownWorld` (model-checked in `check/`) |
| `lib.mem.zone_model` | `packages/lib/mem` | **Forbidden** | IRQ-masked dual-magazine slab allocator protocol (model-checked in `check/`) |
| `core.mem.frames` | `packages/core` | Audited L3 | 48-byte `Frame` record table, atomic CAS state transitions, buddy backing |
| `core.mem.kspace` | `packages/core` | Audited L3 | Final W^X table construction, direct map, dynamic 32 KiB slot buddy, `kmapMemory`/`kmapDevice`/`kstackAlloc` |
| `core.mem.zone` | `packages/core` | Audited L3 | 20 kernel size-class zones (`16 B`..`64 KiB`), per-CPU magazines, `0xdeadc0de` poison, fault injection |
| `core.mem.shootdown` | `packages/core` | Audited L3 | Kernel wiring of `lib.mem.shootdown` (`tlbi ish` on `arm64`, SBI RFNC on `riscv64`, IPI on `amd64`) |

## Frame records (`@repr(C) Frame`, 48 bytes exact)

```vestra
public enum FrameKind: UInt8 {
    case absent      = 0
    case reserved    = 1
    case free        = 2   // sub = buddy order
    case kernel      = 3   // sub = FrameUse
    case slab        = 4   // sub = zoneId
    case object      = 5   // M2+
    case lent        = 6   // M3+ DMA
    case quarantined = 7   // M3+ DMA
}

@repr(C)
public struct Frame {
    public var state: Atomic[UInt64] // low byte = FrameKind, bits [39:8] = substate
    public var next: UInt32          // buddy list next index (0xffff_ffff = none)
    public var prev: UInt32
    public var owner: UInt64
    public var pageIndex: UInt64
    public var pvFirst: UInt64
    public var pvLast: UInt64
}
comptime { assert(Type.of(Frame).size == 48) }
```

Every state change goes through an atomic CAS helper checking the expected `FrameKind`; any mismatch (double free, freeing reserved/absent page, wrong use tag) panics immediately with the physical address and both states.

## Kernel address space bootstrap (`core.mem.kspace`)

1. Parse EFI memory map via `lib.mem.boot_memory`, subtract kernel image + loader metadata (`kernend - kernelAddr`), subtract `[0, 1 MiB)` on `amd64` (preserving the SIPI real-mode trampoline page at `0x8000`), and subtract FDT `/reserved-memory` regions via allocation-free `lib.machine.fdtReservedMemory`.
2. Compute `directMapPhysBase = alignDown(minRam, 1 GiB)` and carve contiguous physical pages for the 48-byte `Frame` array (`(maxRam - minRam) / 4096 * 48`).
3. Build the final W^X kernel page table using a static `.bss` bootstrap page-table pool:
   - `[imageBase, vb_kernel_text_start)` → `Prot.ro`, `MemType.normal`, global
   - `[vb_kernel_text_start, vb_kernel_data_start)` → `Prot.rx`, `MemType.normal`, global
   - `[vb_kernel_data_start, kernend)` → `Prot.rw`, `MemType.normal`, global
   - All RAM runs → `directMapBase + (pa - directMapPhysBase)` as `Prot.rw`, `MemType.normal`, global
   - Frame array → `FRAME_RECORDS_BASE` as `Prot.rw`, `MemType.normal`, global
   - Early MMIO console (ARM64 PL011) → `DYNAMIC_BASE` (slot 0) as `Prot.rw`, `MemType.device`, global
4. Call `arch.mmu.tableSwitch(rootPa)` and update early console VA to `DYNAMIC_BASE`.
5. Initialize `Frame` table + physical buddy allocator (rank 50), dynamic 32 KiB slot buddy (rank 10, slot 0 reserved), per-CPU 8-stack cache, and the 20 slab zones (rank 40).

## Dynamic mappings & cross-CPU TLB shootdown

- `kmapDevice(pa, size, memtype)` rejects any physical range overlapping RAM (`errno.EINVAL`).
- `kmapMemory(pages, prot)` and `kmapDevice` allocate 32 KiB-aligned dynamic slots with at least one trailing unmapped guard page.
- `kstackAlloc()` allocates one 32 KiB slot: lower 16 KiB unmapped guard (`bit 14 == 0`), upper 16 KiB mapped `Prot.rw` (`bit 14 == 1`), returning `slotBase + 32768`.
- `kmapEnd` clears PTEs → `archTlbShootdown(va, pages)` → frees frames and dynamic slots.
- **amd64 IPI shootdown protocol:** pinned initiator populates its request slot (`va`, `pages`, `remaining = online - 1`), atomically ORs `(1 << me)` into every other online CPU's `pending` bitmask (sending `IpiKind.shootdown` if `0 -> non-zero`), invalidates locally, and spins with interrupts **enabled** until `remaining == 0` so concurrent initiators service each other's shootdowns without deadlock.

## Zone allocator & fault injection

- 20 size classes (`16, 32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 1536, 2048, 3072, 4096, 8192, 16384, 32768, 65536` bytes), up to 256 zones.
- Items ≤ 8 KiB use per-CPU dual magazines (`loaded`, `previous`, capacity `min(62, 32768 / size)`).
- Fast path masks local IRQs (`platformIrqSave`/`platformIrqRestore`) so primary IRQ handlers can allocate/free non-sleeping items safely. Slow-path refills drop locks, re-enable IRQs if allocating frames, and restart without reusing stale CPU IDs or magazine pointers.
- `zoneAllocWait(...) using Sleepable throws(Errno)` requires compile-time `Sleepable`; `zoneAlloc(...) throws(Errno)` is non-blocking.
- Debug poison `0xdeadc0de` written on free and checked on re-alloc; deterministic fault injection (`allocFailSet(.after(n))` / `.every(n)`) exercised during M1 self-tests.

## Verification

- Host unit tests (`tests/host_mem`) test `lib.mmu` across all 3 ISAs, `lib.mem.boot_memory`, `lib.mem.buddy`, and `lib.mem.walker`.
- Stateless model checker (`check/`) verifies both the TLB shootdown protocol (3 planted bugs: skip wait, ack before invalidate, unpinned initiator) and per-CPU dual-magazine allocator (2 planted bugs: unmasked IRQ fast path, stale CPU after slow path) with 100% bug detection.
- In-kernel SMP self-tests exercise frame alloc/free, `kmapMemory`/`kmapDevice` RAM-overlap rejection, cross-CPU TLB shootdown across 4 CPUs, slab zone stress, and fault injection.
