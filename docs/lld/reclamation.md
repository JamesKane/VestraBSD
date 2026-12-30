# LLD: `reclamation`

*Accepted on 2026-12-30.* M3. High-level designs: [05 Execution](../design/05-execution.md), [11 Files and storage](../design/11-storage.md).

**Purpose.** Provide epoch-based safe memory reclamation (SMR / EBR) in L3 (`core.epoch`) over a pure zero-unsafe model-checked core (`packages/lib/epoch`), and use it to power a lock-free VFS name cache (`packages/services/vfs/src/namecache.vst`) that honours Capsicum (`O_RESOLVE_BENEATH`, `..`), mount crossings, negative entries, and `rename`/`unlink`/`rmdir` invalidation.

## Package Boundaries & `forbid`

- **`packages/lib/epoch`** (package `epoch_smr`, `forbid RawMemory, Mmio, Asm, Extern`): pure Vestra epoch state machine (`EpochCore`, per-CPU `activeEpoch`, fixed-capacity retire ring, `enter`, `exit`, `retire`, `poll`, `drain`). Compiled for kernel, `tests/host_m3`, and `check/`.
- **`packages/core/src/epoch.vst`** (module `core.epoch`): kernel-global epoch domain wrapping `epoch_smr`, pinning preemption on `enter` (`linear nonescaping struct EpochGuard`), exposing `withEpoch` and `epochRetire` / `epochPoll` / `epochDrain`.
- **`packages/services/vfs/src/namecache.vst`** (module `vfs.namecache`, `forbid RawMemory, Mmio, Asm, Extern`): lock-free hash-bucket VFS name cache using `core.epoch` for safe entry reclamation without holding any lock on the lookup hot path.

## Vestra Types and Protocol

### Pure Epoch/SMR Core (`packages/lib/epoch`)

```vestra
module epoch_smr
forbid RawMemory, Mmio, Asm, Extern

public const EPOCH_MAX_CPUS: Int = 64
public const EPOCH_MAX_RETIRED: Int = 256

public struct RetiredItem {
    public var inUse: Bool
    public var retireEpoch: UInt64
    public var tag: UInt32
    public var slotId: UInt32
}

public struct EpochCpu {
    // bit 0 = in_read_section, bits 63..1 = observed global epoch
    public var activeEpoch: Atomic[UInt64]
}

public struct EpochCore {
    public var globalEpoch: Atomic[UInt64]
    public var cpuCount: UInt32
    public var cpus: [64]EpochCpu
    public var retired: [256]RetiredItem
    public var pendingCount: Int
}
```

- **Reader enter (`epochEnter`):** disables preemption (pins thread to CPU), reads `e = globalEpoch.load(order: .seqCst)`, stores `(e << 1) | 1` into `cpus[cpu].activeEpoch` with `.seqCst`, and returns a `linear nonescaping struct EpochGuard` whose `sink func exit()` stores `0` with `.release` and re-enables preemption. Zero shared cache-line writes, zero locks!
- **Retire (`epochRetire`):** caller unlinks the slot from the lock-free structure first (`.release`), then stamps `retireEpoch = globalEpoch.fetchAdd(1, order: .seqCst)` and appends `(tag, slotId)` to the retire list under `RANK_EPOCH = 45`.
- **Poll / Reclaim (`epochPoll` / `epochDrain`):** computes `minActive = min(cpuEpoch)` across all CPUs where `(activeEpoch & 1) != 0` using `.seqCst` loads. Every retired item with `retireEpoch < minActive` (strict `<`, or all items when no CPU is active) is guaranteed unreachable by any reader and is handed to the reclaim callback (`onFree(tag, slotId)`).

### Lock-Free VFS Name Cache (`packages/services/vfs/src/namecache.vst`)

- Fixed power-of-two bucket table (`NC_BUCKETS = 256`) of atomic head indices (`Atomic[UInt32]`, `0 = empty`) into a fixed pool of `NC_MAX_ENTRIES = 512` `NcEntry` slots, each carrying `next: Atomic[UInt32]`, `valid: Atomic[UInt32]`, `parentId`, `targetId` (`0` = negative entry), `hash`, `nameLen`, and `name: [64]UInt8`.
- **Fast lookup (`ncLookup`):** enters `core.epoch.withEpoch`, walks the bucket's atomic `next` chain with `.acquire`, checks `valid.load(.acquire) != 0`, matches `(parentId, hash, name)`, retains the target vnode only if not `VN_RECLAIMING`/`VN_DEAD`, and exits the epoch. Zero locks on hit!
- **Insert / Invalidate (`ncEnter`, `ncPurgeEntry`, `ncPurgeVnode`, `ncPurgeAll`):** acquires `gNcWriteLock` (`RANK_NAMECACHE = 17`), clears `valid = 0` (`.release`), unlinks from bucket head/prev (`.release`), and schedules slot reuse via `core.epoch.epochRetire`. The slot is never overwritten or recycled until `epochPoll` proves every concurrent reader has left the epoch!
- **Capsicum & Mount Safety:** `ncLookup` runs per path component inside `vfs.vnode`, preserving `O_RESOLVE_BENEATH`, `..`, symlink depth limits, and mount-point traversal.
- **Shrinker:** registers with `core.page_cache.shrinkerRegister` so memory pressure purges cached entries and triggers `epochPoll`.

## Lock-Rank Ordering

- Readers acquire **no locks** (only CPU preemption pin via `exec_sched.schedPin` / `schedUnpin`).
- Writers take `RANK_NAMECACHE = 17` (after `RANK_VFS = 14`, before `RANK_ZONE = 40`).
- `core.epoch` retire list takes `RANK_EPOCH = 45` (between `RANK_ZONE = 40` and `RANK_FRAMES = 50`).

## Verification

- `check/` model (`epoch-smr`) over `epoch_smr` logic:
  - Clean: concurrent reader traversing a retired slot vs writer unlinking + retiring + polling never triggers use-after-free.
  - Planted bugs: (1) freeing when `retireEpoch <= minActive` instead of `< minActive`; (2) failing to advance `globalEpoch` before retiring.
- `tests/host_m3` unit tests for multi-epoch retirement, active-reader pinning, drain, and name-cache invalidation.
- QEMU 4-CPU verification: concurrent path lookups racing with `rename`/`unlink`/`rmdir` on UFS2 and `tmpfs`.

## Non-Goals

- Full-path reverse lookup (`vn_fullpath`) acceleration beyond parent-link traversal (M4).
