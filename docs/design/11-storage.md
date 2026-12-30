# 11 Files and storage

**Purpose.** Provide the VFS layer, unified page cache, filesystems, and GEOM-compatible storage graph with typed lifetimes, `linear` I/O requests, and zero-unsafe host-fuzzed on-disk format parsers.

## What it replaces

| FreeBSD | VestraBSD (Vestra) |
|---|---|
| VFS (`vnode`, `vop_vector`, namei, `VIRF_DOOMED` flags) | Explicit `enum VnodeState` state machine (model-checked in `check/`) and `protocol FsOps` implementations |
| `struct buf` + VM object dual layer | Direct L3 page cache ([06](06-memory.md)); block-device buffering is a client of it |
| GEOM graph (classes, geoms, providers, consumers) | Same visible model (`/dev/geom.ctl`, `kern.geom.confxml`, `gpart`), powered by L3 leases ([07](07-lifetimes.md)) |
| CAM transport + `newbus` glue | Pure zero-unsafe SCSI/ATA command-set package (`lib.scsi`) + `pass(4)` compatibility; lifetimes from L2/L3 |

## VFS and vnodes

```vestra
module services.vfs
forbid RawMemory, Mmio, Asm, Extern

public enum VnodeState {
    case constructing
    case active(users: UInt32)
    case cached             // zero users; eligible for reclaim
    case reclaiming         // filesystem tearing down
    case dead               // revoked or forcibly unmounted
}
```

- **Non-nesting vnode locks:** VFS acquires all locks needed for multi-vnode operations (`rename`) in canonical order; operations requiring an exclusive vnode lock take a `nonescaping` locked handle (`VnodeLockGuard`).
- **Lock-free name cache:** runs over L3's epoch reclamation (`using EpochCtx`, [05](05-execution.md)), honours Capsicum (`O_RESOLVE_BENEATH`, no `..` escape), jail roots, optional case-insensitive mounts, and reverse file-to-path lookup.
- **Unified page cache:** `read`, `write`, `mmap`, and `sendfile` share the vnode's `VmObject`. Filesystems supply block mapping (`bmap`); VFS handles read-ahead, write-back, `fsync`, and sticky write-error delivery to open descriptors.
- **Descriptors:** full contract for `kqueue` vnode filters, `flock`/`fcntl` locks, extended attributes, POSIX.1e/NFSv4 ACLs, `aio`, `sendfile`, `copy_file_range`, and `inotify` (designed alongside `kqueue`).

## Filesystems

Each on-disk filesystem splits into two zero-unsafe packages (`forbid RawMemory, Mmio, Asm, Extern`):
1. **`packages/lib/fs-<name>` (pure Vestra):** parses superblocks, inodes, directories, and journals from `Span[UInt8]` using `loadAs[T]` and `std.endian`; compiles on the host for fuzzing and round-trip checking against stock FreeBSD images.
2. **`packages/services/fs-<name>` (kernel):** implements `protocol FsOps` and bridges to VFS and the page cache.

| Filesystem | Role | Milestone |
|---|---|---|
| `devfs`, `tmpfs` | `/dev` projection, `/tmp` and preloaded RAM root | M2 |
| `UFS2` (soft updates + SU+J) | First persistent root filesystem (charter D6), ported from `sys/ufs` | M3 |
| `msdosfs` | EFI System Partition | M3 |
| `nullfs`, `fdescfs`, `procfs` | Jails and base utilities | M4 / C1 |
| `cd9660`, `udf`, `fusefs`, `nfs` | Media and `GENERIC` breadth | Track C |
| **ZFS** | Decided in Z0 (native clean-room Vestra ZFS vs OpenZFS C module) | Track Z |

### ZFS (charter D6)

Preferred direction: a native, BSD-2-Clause Vestra ZFS compatible where it counts (on-disk format + reference feature flags, `zfs send`/`recv` streams, `/dev/zfs` `nvlist` ioctls for unmodified `zfs`/`zpool`/`bectl`, and `loader.efi` boot), directly integrated with our single page cache and lease-managed storage graph.

Because CDDL code is never mixed into or translated into BSD files, OpenZFS sources remain unread until Z0 evaluates public format specifications, BSD-licensed `stand/libsa/zfs` files, and `zdb`-inspected pools. If Z0 concludes a native writing implementation is out of reach, the fallback is OpenZFS built from source as an isolated CDDL foreign module over `ckpi` ([15](15-modules.md)). Either way, read-only import comes first, and write support requires power-cut round trips with stock FreeBSD.

## Storage graph and disks

- GEOM classes (`disk`, `part` GPT/MBR, `label`, `md`, then `mirror`/`stripe`/`eli`) implement `protocol GeomClass`.
- **`linear struct BioRequest`:** block I/O requests are `linear` values completed **exactly once** via `sink func complete(_ status: Errno)`. Dropping a bio without completing it — even on an error or orphan path — is a compile error, preventing hung I/O waiters by construction.
- NVMe talks directly to the storage graph (`nvmecontrol` pass-through preserved); SCSI, ATA, USB storage, and SD/eMMC use the shared transport library.
