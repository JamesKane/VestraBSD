# LLD: `device-memory`

*Accepted on 2026-12-30.* M3. High-level designs: [06 Memory](../design/06-memory.md), [07 Leases and lifetimes](../design/07-lifetimes.md).

**Purpose.** Provide typed device memory views (`MemView`), lease-tracked `linear struct DmaLoan` and `linear struct DmaCoherent` mappings, automatic bounce buffering, cache coherence maintenance across `amd64`/`arm64`/`riscv64`, and frame lending/quarantine states (`FRAME_LENT`, `FRAME_QUARANTINED`) so hardware can never DMA into freed memory and drivers can never leak an active DMA loan.

## Package Boundaries & `forbid`

- **`packages/arch/src/platform_hw.vst`**: `archDmaCacheSync(va, len, dir)` (memory barrier on coherent platforms; `dc cvac` / `dc civac` + `dsb sy` on non-coherent ARM64).
- **`packages/core/src/mem_frames.vst`**: `frameLend(pa, order)` (`FRAME_FREE` / `FRAME_KERNEL` → `FRAME_LENT`) and `frameReturnLent(pa, order, isolated)` (`FRAME_LENT` → `FRAME_FREE` if `isolated`, else `FRAME_QUARANTINED`), plus `dmaQuarantinedFrames()`.
- **`packages/core/src/dma.vst`** (module `core.dma`): `MemView`, `DmaDir`, `linear struct DmaLoan`, `linear struct DmaCoherent`, bounce buffers, and Step 6 automatic settlement hooks for `core.lease`.
- **Drivers (`packages/drivers/*`, `forbid RawMemory, Mmio, Asm, Extern`)**: hold `DmaLoan` / `DmaCoherent` values and read/write coherent rings or bounced buffers strictly via safe indexed `core.dma` helpers (zero `RawMemory` in L4).

## Vestra Types

```vestra
module core.dma

public enum DmaDir: UInt8 {
    case toDevice      = 0
    case fromDevice    = 1
    case bidirectional = 2
}

public struct MemView {
    public let busOffset: UInt64   // added to PA when no IOMMU is present
    public let maxAddr: UInt64     // e.g. 0xffff_ffff for 32-bit, UInt64.max for 64-bit
    public let cacheCoherent: Bool // true on amd64 & QEMU virt; false requires cache ops
    public let hasIommu: Bool      // false in M3 QEMU; true in M6 (SMMUv3/AMD-Vi/VT-d)
}

// Linear handle for an active single-transfer DMA loan (bounce or direct).
// Cannot be dropped silently; must be retired via `retire(...)` on every path.
public linear struct DmaLoan {
    private let leaseId: UInt32
    private let grantId: UInt32
    private let physAddr: types.PhysAddr
    private let busAddr: types.BusAddr
    private let order: UInt32
    private let byteLen: Int
    private let dir: DmaDir

    public func deviceAddress() -> types.BusAddr { self.busAddr }
    public func length() -> Int { self.byteLen }

    // Copies data into bounce page before device start (for toDevice/bidirectional).
    public func writeFrom(_ src: Span[UInt8])

    // Syncs cache, copies bounce data into `dst` (for fromDevice/bidirectional),
    // unregisters DMA grant from lease, and returns/quarantines physical frames.
    public sink func retire(_ dst: inout MutSpan[UInt8], isolated: Bool)
    public sink func retireNoCopy(isolated: Bool)
}

// Linear handle for a physically contiguous coherent DMA allocation (e.g. virtqueue rings).
public linear struct DmaCoherent {
    private let leaseId: UInt32
    private let grantId: UInt32
    private let physAddr: types.PhysAddr
    private let busAddr: types.BusAddr
    private let order: UInt32
    private let byteLen: Int

    public func deviceAddress() -> types.BusAddr { self.busAddr }
    public func length() -> Int { self.byteLen }

    // Safe bounds-checked volatile/atomic accesses for zero-unsafe L4 drivers.
    public func readU8(at off: Int) -> UInt8
    public func readU16(at off: Int) -> UInt16
    public func readU32(at off: Int) -> UInt32
    public func readU64(at off: Int) -> UInt64
    public func writeU8(at off: Int, _ v: UInt8)
    public func writeU16(at off: Int, _ v: UInt16)
    public func writeU32(at off: Int, _ v: UInt32)
    public func writeU64(at off: Int, _ v: UInt64)
    public func loadAcqU8(at off: Int) -> UInt8
    public func loadAcqU16(at off: Int) -> UInt16
    public func loadAcqU32(at off: Int) -> UInt32
    public func storeRelU16(at off: Int, _ v: UInt16)
    public func storeRelU32(at off: Int, _ v: UInt32)
    public func storeRelU64(at off: Int, _ v: UInt64)

    public sink func free(isolated: Bool)
}
```

## Ownership, Lifetimes, and Lock Order

- Every active `DmaLoan` and `DmaCoherent` registers a `GrantKind.dma` entry in its owning `Lease` ledger.
- `frameLend` / `frameReturnLent` acquire `gFrameLock` (`RANK_FRAMES = 50`).
- During Step 6 of `Lease` teardown, any DMA grant still registered in the ledger is settled using `isolated = lease.hwIsolated`. Frames from an isolated device return cleanly to `FRAME_FREE`; frames from a non-isolatable device transition permanently to `FRAME_QUARANTINED` and increment `dmaQuarantinedFrames()`.
- Because `DmaLoan` and `DmaCoherent` are `linear`, `vestrac` statically rejects any driver code path (including `try` early returns) that drops an active DMA mapping without retiring it.

## Failure Handling

- `dmaAllocCoherent` and `dmaAllocLoan` throw `Errno.ENOMEM` if contiguous frames cannot be allocated or exceed `view.maxAddr`, leaving zero entries in the lease ledger.
- Zero-length or oversized (`> 64 KiB` single bounce loan in M3) requests throw `Errno.EINVAL`.

## Verification

- `tests/host_m3` tests covering `MemView` bounds checking, `LENT -> FREE` vs `LENT -> QUARANTINED` accounting, and bounce-buffer round-trips.
- `check/` model (`lease-gate-ending`) asserting Step 6 DMA settlement strictly precedes Step 7 request failure.
- QEMU 4-CPU `virtio-blk` / `virtio-rng` operation and forced unbind across all 3 ISAs.

## Non-Goals

- Hardware IOMMU backends (SMMUv3, AMD-Vi, VT-d) — deferred to M6.
- Multi-segment IOMMU scatter-gather coalescing (M3 uses contiguous coherent rings and contiguous per-request bounce segments).
