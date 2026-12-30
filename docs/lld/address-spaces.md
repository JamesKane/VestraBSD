# LLD: `address-spaces`

*Accepted (2026-12-30). M2. High-level design: [06 Memory](../design/06-memory.md).*

**Purpose.** Implement user virtual address spaces with a zero-unsafe range map (`packages/lib/maps`), reference-counted shadow-chain `VmObject`s (`packages/core/src/mem_vmobj.vst`), per-slot page concurrency states, copy-on-write `fork`, demand-zero and file-backed faulting, and per-process user page tables across `amd64`, `arm64`, and `riscv64`.

## Package & Capability Boundaries

| Package / Module | Capabilities | Responsibility | Host-testable? |
|---|---|---|---|
| `packages/lib/maps` (`package name = "maps"`) | `forbid RawMemory, Mmio, Asm, Extern` | Sorted non-overlapping VA interval map (`RangeMap`), O(log n) lookup, gap search (`findSpace`), atomic split/unmap/protect/clone | Yes (`tests/host_m2`) |
| `packages/core/src/mem_vmobj.vst` | L3 audited (`RawMemory`) | Handle-indexed `VmObject` pool, 2-level 64-way radix page index (up to 4096 pages = 16 MiB per object; expandable), per-slot states (`EMPTY`/`CLAIMED`/`RESIDENT`/`LEAVING`), shadow backing chain, `soleView` | Yes (`check/` model) |
| `packages/core/src/mem_vmspace.vst` | L3 audited (`RawMemory`) | `VmSpace` (`SleepLock` + `RangeMap` + per-ISA user PT root + shared page), `mmap`/`munmap`/`mprotect`, page fault resolution, COW `fork`, kernel direct-map load helpers | Kernel + `check/` |

## Range Map (`packages/lib/maps`)

```vestra
module maps
forbid RawMemory, Mmio, Asm, Extern

public struct MapEntry {
    public var start: UInt64
    public var end: UInt64
    public var objId: UInt32       // VM_OBJ_NONE (0) for guard/none
    public var offset: UInt64      // byte offset within VmObject
    public var prot: UInt8         // PROT_READ | PROT_WRITE | PROT_EXEC
    public var maxProt: UInt8
    public var isShared: Bool
    public var needsCopy: Bool
    public var isStack: Bool
}
```

- Maintains up to `MAX_MAP_ENTRIES = 128` sorted, non-overlapping page-aligned entries `[start, end)` inside `[USER_MIN_VA, USER_MAX_VA - 4096)`.
- Rejects zero-length, unaligned, out-of-range, or overlapping inserts with `errno.EINVAL` / `errno.ENOMEM`.
- `removeRange(start, end)` and `protectRange(start, end, prot)` cleanly trim or split middle entries (checking capacity before mutating so `ENOMEM` leaves the map untouched).
- `findSpace(len, hint, minVa, maxVa)` honours fixed/hinted addresses when free and otherwise allocates from the upper mmap arena downward without colliding with existing entries.

## VM Objects & Slot State Machine (`core.mem_vmobj`)

Each page index in an object's 2-level radix directory (`64 × 64 = 4096` pages = 16 MiB, extensible via indirect blocks) stores a 64-bit slot word guarded by the object's `RawSpinLock` (`RANK_VMOBJ = 22`) plus a wait-channel wakeup on slot state changes:

| Slot state | Meaning |
|---|---|
| `SLOT_EMPTY` | No resident frame; fault walks `backing` shadow chain or allocates a zeroed frame |
| `SLOT_CLAIMED` | One thread owns resolution (frame alloc / COW copy); concurrent faults sleep until settled |
| `SLOT_RESIDENT` | Holds physical frame PA + reader count (concurrent read faults proceed without serialization) |
| `SLOT_LEAVING` | Truncation/teardown in progress; waits for readers to drain to 0 before freeing frame |

- **`soleView`:** `true` for private anonymous objects that have never been forked/shared; cleared on `fork` or shared mapping. When `refs == 1`, a write fault on a read-only COW page promotes in place without copying.
- **Zero-unsafe handle API for L5:** L5 (`tmpfs`, `execve`) interacts with `VmObject` solely via opaque `UInt32` `VmObjId` handles (`vmObjCreate`, `vmObjRetain`, `vmObjRelease`, `vmObjRead`, `vmObjWrite`, `vmObjTruncate`), keeping L5 100% free of `RawMemory`.

## Fault Resolution & COW `fork` (`core.mem_vmspace`)

1. Acquire `space.lock` (`SleepLock`, `using Sleepable`).
2. Look up `MapEntry` covering `faultVa & ~4095`. Verify access (`read`/`write`/`exec`) against `entry.prot`; if disallowed or unmapped, return `errno.EACCES` / `errno.EFAULT` (mapped to `SIGSEGV` by caller).
3. If writing and `entry.needsCopy`: create a shadow `VmObject` backed by `entry.objId`, attach it to the entry, and clear `entry.needsCopy`.
4. Resolve page `pgIdx = (entry.offset + (pageVa - entry.start)) / 4096`:
   - Walk `obj` → `backing` chain to locate resident PA (or allocate a zeroed frame if empty everywhere).
   - On write fault where PA came from `backing` (or shared copy-on-write): allocate a fresh frame, copy 4 KiB via direct map, insert into top `obj`, unmap stale RO PTE + TLB shootdown, and enter writable PTE (`PROT_RW`).
   - On read/exec fault: enter PTE with `PROT_RO` (if COW/shared write-protected) or `PROT_RX`/`PROT_RW` as permitted by `entry.prot`.
5. **`vmSpaceFork(parentId)`:** locks parent, creates child `VmSpace`, clones all `MapEntry`s; for every `MAP_PRIVATE` entry sets `needsCopy = true` on both parent & child, downgrades parent's writable user PTEs to `PROT_RO`, and triggers cross-CPU TLB shootdown. `MAP_SHARED` entries retain the same `VmObjId`.

## Per-ISA User Page Tables

- **`amd64`:** each `VmSpace` allocates a 4 KiB PML4 whose upper 256 entries (`256..511`) mirror `memKernelRoot()`; `archSwitchUserTable` writes `CR3`.
- **`arm64`:** kernel stays in `TTBR1_EL1`; each `VmSpace` owns a 4 KiB `TTBR0_EL1` root; `archSwitchUserTable` writes `TTBR0_EL1` + `dsb ish; tlbi vmalle1is; isb`.
- **`riscv64` (Sv39):** each `VmSpace` allocates a 4 KiB L2 root whose upper 256 entries (`256..511`) mirror `memKernelRoot()`; `archSwitchUserTable` writes `satp` + `sfence.vma`.

## Non-Goals (M2)

- Pageout daemon / swap / ASID allocator reuse optimization (M3/M4).
- `madvise` / `mincore` / `mlock` (M4).

## Verification

- Native host tests (`tests/host_m2`) for `packages/lib/maps` (insert, split, overlap rejection, protect, gap search, clone).
- `check/` concurrency model for `VmObject` slot transitions (`EMPTY` → `CLAIMED` → `RESIDENT` → `LEAVING`) with planted bugs.
- Live 4-CPU COW `fork` + dynamic `ld-elf.so.1` `mmap`/`mprotect` tests across all 3 ISAs.
