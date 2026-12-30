# LLD: `storage-graph`

*Accepted on 2026-12-30.* M3. High-level designs: [11 Files and storage](../design/11-storage.md), [07 Leases and lifetimes](../design/07-lifetimes.md).

**Purpose.** Implement a zero-unsafe GEOM-compatible storage graph (`packages/services/geom`, `forbid RawMemory, Mmio, Asm, Extern`) over a pure zero-unsafe GPT/MBR parser (`packages/lib/geom`), supporting disk registration (`vtbd0`, `vtbd1`), GPT/MBR partition tasting (`vtbd0p1`, `vtbd0p2`), GPT partition labels (`gpt/<label>`), memory disks (`md0`), `linear struct BioRequest` completion discipline, orphan/spoil teardown over `Gate`, and FreeBSD-compatible `kern.geom.confxml` sysctl projection.

## Package Boundaries & `forbid`

- **`packages/lib/geom`** (package `geom_part`, `forbid RawMemory, Mmio, Asm, Extern`): pure Vestra GPT + MBR parser, IEEE CRC32 verifier, UTF-16LE GPT label decoder, FreeBSD GPT type GUID recognizer. Compiled for both kernel and host tests/fuzzing.
- **`packages/services/geom`** (package `svc_geom`, `forbid RawMemory, Mmio, Asm, Extern`): kernel GEOM provider/consumer graph, `DEV`, `PART`, `LABEL`, and `MD` classes, `BioRequest` I/O dispatch, orphan/spoil cascade, and `kern.geom.confxml` formatter.

## Vestra Types

### Pure Partition Parser (`packages/lib/geom`)

```vestra
module geom_part
forbid RawMemory, Mmio, Asm, Extern

public enum PartScheme: UInt8 {
    case none = 0
    case gpt  = 1
    case mbr  = 2
}

public enum PartKind: UInt8 {
    case unknown     = 0
    case efi         = 1
    case freebsdUfs  = 2
    case freebsdBoot = 3
    case freebsdSwap = 4
    case freebsdZfs  = 5
    case msdos       = 6
}

public struct PartEntry {
    public var index: UInt32       // 1-based partition number (p1, p2 / s1, s2)
    public var startLba: UInt64
    public var sectorCount: UInt64
    public var kind: PartKind
    public var typeGuid: [16]UInt8
    public var partGuid: [16]UInt8
    public var label: [40]UInt8    // UTF-16LE GPT name decoded to ASCII
    public var labelLen: Int
}
```

- Validates MBR signature (`0x55AA`), protective MBR vs real MBR partitions, GPT primary header signature (`"EFI PART"`), header CRC32, partition array CRC32, LBA bounds, and non-overlapping partition ranges.
- Recognizes FreeBSD GPT type GUIDs (`516e7cb6-6ecf-11d6-8ff8-00022d09712b` `freebsd-ufs`, `c12a7328-f81f-11d2-ba4b-00a0c93ec93b` `efi`, `516e7cb5-...` `freebsd-swap`, `516e7cba-...` `freebsd-zfs`, `ebd0a0a2-...` `ms-basic-data`).

### Kernel GEOM Graph (`packages/services/geom`)

```vestra
module svc_geom.graph
forbid RawMemory, Mmio, Asm, Extern

public enum BioCmd: UInt8 {
    case read  = 0
    case write = 1
    case flush = 2
}

// Linear block I/O request token: MUST be completed exactly once via `complete(...)`.
public linear struct BioRequest {
    public let id: UInt32
    public let providerId: UInt32
    public let cmd: BioCmd
    public let offset: UInt64
    public let length: Int

    public sink func complete(_ err: errno.Errno?) -> errno.Errno?
}
```

- **Provider (`GeomProvider`):** owns a `lease_core.Gate` for lock-free hot-path I/O entry and safe orphan drain, `name` (`vtbd0`, `vtbd0p1`, `vtbd0p2`, `gpt/rootfs`, `md0`), `mediaSize`, `sectorSize`, `readOnly`, class (`DISK`, `PART`, `LABEL`, `MD`), parent provider + byte offset remap, and block backend handle.
- **Tasting pipeline:** when a disk (`vtbd0`) or memory disk (`md0`) provider is published:
  1. `DEV` class publishes `/dev/<name>` in `devfs`.
  2. `PART` class reads LBA `0..33` (first 17 KiB), runs `geom_part.parseTable`, and creates child providers (`vtbd0p1`, `vtbd0p2`, ...) remapping offsets and enforcing bounds.
  3. `LABEL` class publishes `gpt/<label>` alias providers and `/dev/gpt/<label>` devfs nodes for named GPT partitions.
- **Orphan & Spoil:**
  - When a driver's lease ends (forced unbind or hot-unplug), the block driver calls `geomOrphan(providerId)`.
  - `geomOrphan` closes the provider's `Gate`, recursively orphans all child partition and label providers, unregisters `/dev/*` entries, rejects new I/O immediately with `Errno.ENXIO`, and waits for in-flight BIOs to drain before returning.
  - Opening a parent provider for write triggers `spoil` on idle child partition providers so modified tables re-taste cleanly.
- **`kern.geom.confxml`:** renders live classes (`DISK`, `MD`, `PART`, `LABEL`, `DEV`), geoms, providers (name, `mediasize`, `sectorsize`), and consumers directly from the live graph table.

## Lock-Rank Ordering

- `RANK_GEOM = 13` (between `RANK_LEASE = 12` and `RANK_VFS = 14`).
- `geomIo` enters the provider's `Gate` (`linear nonescaping GateGuard`) without holding the GEOM topology lock, preventing lock inversion during I/O completion or orphan drain.

## Verification

- `tests/host_m3`: unit tests + 100k+ mutation fuzzing runs over `geom_part` covering valid GPT, MBR, corrupted CRCs, truncated headers, overlapping ranges, and UTF-16LE labels.
- `check/` model (`geom-orphan-io`) verifying concurrent `geomIo` vs `geomOrphan` never accesses freed provider state and drains cleanly.
- QEMU 3-ISA verification: GPT disk with ESP + UFS2 `rootfs` produces `/dev/vtbd0`, `/dev/vtbd0p1`, `/dev/vtbd0p2`, `/dev/gpt/rootfs`, `md0`, and `kern.geom.confxml`; forced unbind of `vtbd0` under active I/O cascades orphan cleanly and empties the lease ledger.

## Non-Goals

- Full `/dev/geom.ctl` live `gpart` write ioctl mutations (deferred to M4).
- RAID/encryption GEOM classes (`mirror`, `stripe`, `eli` — Track C).
