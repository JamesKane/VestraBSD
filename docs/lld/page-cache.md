# LLD: `page-cache`

*Accepted on 2026-12-30.* M3. High-level designs: [06 Memory](../design/06-memory.md), [11 Files and storage](../design/11-storage.md).

**Purpose.** Unify file I/O (`read`, `write`, `mmap`), block-device metadata caching, sequential read-ahead, dirty-page write-back, `fsync`/`fdatasync`/`sync`, sticky write-error tracking, and memory-pressure shrinkers onto L3's `core.mem_vmobj` 2-level 512-way radix page store.

## Package Boundaries & `forbid`

- **`packages/core/src/mem_vmobj.vst`**: extends the 64-bit radix slot word with `SLOT_DIRTY` (bit 52), `SLOT_WRITEBACK` (bit 53), and `SLOT_ERROR` (bit 54) while preserving bits `[1:0]` (slot state), `[11:2]` (reader count), and `[51:12]` (physical page address). Adds per-object `dirtyCount`, `stickyErr`, `lastReadPindex`, `seqRunLen`, and pager callback registration (`PagerFn`).
- **`packages/core/src/page_cache.vst`** (module `core.page_cache`): high-level `pcacheRead` (with sequential read-ahead up to 4 pages), `pcacheWrite`, `pcacheSync`, `pcacheTakeError`, `pcacheInvalidate`, `pcacheReclaimClean`, and the global `Shrinker` registry + `pageDaemonReclaim`.
- **Upper layers (`services/vfs`, `services/fs_ufs`, `services/fs_msdos`)**: remain strictly zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`), accessing cached pages exclusively through `core.page_cache` `Span[UInt8]` / `MutSpan[UInt8]` APIs.

## Vestra Types and Slot Encoding

```vestra
// 64-bit radix slot word (core.mem_vmobj):
//   bits [1:0]   = state (0=EMPTY, 1=CLAIMED, 2=RESIDENT, 3=LEAVING)
//   bits [11:2]  = reader count
//   bits [51:12] = 4 KiB-aligned physical page address
//   bit  52      = SLOT_DIRTY
//   bit  53      = SLOT_WRITEBACK
//   bit  54      = SLOT_ERROR

public const SLOT_DIRTY: UInt64     = 1 << 52
public const SLOT_WRITEBACK: UInt64 = 1 << 53
public const SLOT_ERROR: UInt64     = 1 << 54

public struct PagerOps {
    public let ctx: UInt64
    public let pageIn: fn(UInt64, UInt64, inout MutSpan[UInt8]) using exec_sched.Sleepable -> errno.Errno?
    public let pageOut: fn(UInt64, UInt64, Span[UInt8]) using exec_sched.Sleepable -> errno.Errno?
}

public struct ShrinkerEntry {
    public let name: StrConst
    public let ctx: UInt64
    public let shrink: fn(UInt64, Int) -> Int
}
```

## Core Operations (`core.page_cache`)

- `pcacheAttachPager(objId, pager)` — binds filesystem or block-device `pageIn` / `pageOut` callbacks to a `VmObject`.
- `pcacheRead(objId, offset, dst, len) using Sleepable throws(Errno) -> Int` — fetches pages on demand via `pageIn` on misses; when sequential accesses are detected (`pindex == lastReadPindex + 1`), prefetches up to 4 pages ahead within `sizeBytes`.
- `pcacheWrite(objId, offset, src, len) using Sleepable throws(Errno) -> Int` — populates partial pages via `pageIn` when overwriting a subset of a 4 KiB page, copies `src`, marks the slot `SLOT_DIRTY`, and increments `dirtyCount`.
- `pcacheSync(objId, startPindex, endPindex) using Sleepable throws(Errno)` — scans dirty slots in ascending `pindex` order, transitions `SLOT_DIRTY -> SLOT_WRITEBACK`, invokes `pageOut` **without** holding `gVmObjLock`, clears `SLOT_WRITEBACK` on success (or restores `SLOT_DIRTY` + records `stickyErr` on failure).
- `pcacheTakeError(objId) -> errno.Errno?` — atomically reads and clears `stickyErr` for `fsync(2)` / `close(2)`.
- `pcacheInvalidate(objId, fromPindex)` — evicts pages at or beyond `fromPindex` (used on `truncate` and unmount).
- `pcacheReclaimClean(objId, targetPages) -> Int` — evicts clean unmapped `RESIDENT` pages (`RESIDENT -> LEAVING -> EMPTY`) and frees their physical frames back to `core.mem_frames`.
- `shrinkerRegister(name, ctx, shrink)` / `pageDaemonReclaim(targetPages) -> Int` — invokes all registered shrinkers (clean page-cache pages, cached vnodes, name-cache entries) when free frames dip below low-water mark (1/16 of usable RAM) or on demand.

## Ownership, Coherency, and Lock Order

- `read(2)`, `write(2)`, and `mmap(2)` on regular UFS2/`msdosfs`/`tmpfs` files share the same vnode `vmObjId`, so `mmap` writes are immediately visible to `read(2)` and vice versa with zero double buffering.
- UFS2 metadata caching (superblock, cylinder groups, indirect blocks, directories) uses a dedicated block-backed `VmObject`, so `pcacheSync` + `BioCmd.flush` enforces strict write ordering.
- Lock rank: `RANK_VFS (14)` → `RANK_VMSPACE (15)` → `RANK_VMOBJ (16)` → `RANK_FRAMES (50)`. Pager I/O (`pageIn` / `pageOut`) always runs **without** holding `gVmObjLock` while the slot is in `SLOT_CLAIMED` or `SLOT_WRITEBACK`.

## Failure Handling

- On `pageIn` failure (`EIO` / `ENXIO`), the `SLOT_CLAIMED` entry reverts to `SLOT_EMPTY`, returns its frame to `mem_frames`, and propagates the exact `Errno`.
- On `pageOut` failure, `SLOT_DIRTY` is preserved (never silently discarding dirty user data), `stickyErr` is set, and `pcacheSync` throws the error to `fsync(2)`.

## Verification

- `tests/host_m3` tests covering `pcacheRead`/`pcacheWrite`, read-ahead, ascending `pcacheSync` write-back order, sticky error delivery, and shrinker reclamation.
- Existing `check/` model (`vmobj-slot-claim`) continues to hold with dirty/writeback transitions.
- QEMU 3-ISA tests verifying `mmap` + `write` + `fsync` coherency on UFS2 and power-cut durability after `fsync`.

## Non-Goals

- Swap devices and anonymous paging to disk (M4+).
- Multi-threaded background `bufdaemon` tuning (M3 uses synchronous `fsync`/`sync` + explicit shrinker/flush hooks).
