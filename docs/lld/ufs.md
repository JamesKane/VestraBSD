# LLD: `ufs`

*Accepted on 2026-12-30.* M3. High-level designs: [11 Files and storage](../design/11-storage.md), [Charter D6](../charter.md#decisions).

**Purpose.** Implement a crash-consistent, FreeBSD-16-compatible UFS2 filesystem (`packages/lib/fs_ufs` pure zero-unsafe format/journal library + `packages/services/fs_ufs` kernel VFS driver) and FAT12/16/32 `msdosfs` (`packages/lib/fs_msdos` + `packages/services/fs_msdos`) so VestraBSD boots root directly from UFS2 on `virtio-blk`, mounts EFI System Partitions, and passes bidirectional `fsck_ffs` round trips with stock FreeBSD including after sudden QEMU power cuts.

## Package Boundaries & `forbid`

All four packages declare `forbid = ["RawMemory", "Mmio", "Asm", "Extern"]` in `Vestra.toml` and carry **0 entries** in `unsafe-audit.tsv`:

1. **`packages/lib/fs_ufs`** (package `fs_ufs`):
   - Exact FreeBSD 16 UFS2 on-disk format (`FS_UFS2_MAGIC = 0x19540119`, `SBLOCK_UFS2 = 65536`, `SBLOCK_PIGGY = 262144`, `struct fs`, `struct cg`, `struct ufs2_dinode`, `struct direct`, SU+J `jsegrec`/`jblkrec`/`jmvrec`/`jrefrec`/`jtrncrec`) parsed and serialized via explicit bounds-checked little-endian `Span[UInt8]` / `MutSpan[UInt8]` helpers — never raw unaligned pointer casts.
   - **FreeBSD 16 check-hashes (Castagnoli CRC32C):** computes and verifies `fs_ckhash` (`FS_METACKHASH` / `CK_SUPERBLOCK`), cylinder group `cg_ckhash` (`CK_CYLGRP`), and `fs_cstotal` / `cg_cs` summaries so stock FreeBSD 16 `fsck_ffs -f -n` and `mount` accept every superblock and cylinder group with zero warnings.
   - **Bitmap & block-map helpers:** exact fragment/full-block allocation (`cg_blksfree`, `cg_frsum`, `cg_clustersum`/`cg_clustersfree`), inode bitmap allocation (`cg_inosused`, `cg_initediblk` lazy-init advancement), and direct + single/double/triple indirect block offset math (`NDADDR = 12`, `NIADDR = 3`).
   - **Directory parser/mutator:** FreeBSD `DIRBLKSIZ = 512` chunked directory entries (`d_ino`, `d_reclen`, `d_type`, `d_namlen`, `d_name`), validating `d_reclen` 4-byte alignment/bounds and splitting/coalescing free space cleanly on create/unlink/rename.
   - **SU+J Journal parser & recovery (`fs_ufs.suj`):** locates `.sujournal` when `FS_SUJ` is set, validates `jsegrec` magic/CRC32C/sequence chain, and reconciles uncommitted journal state cleanly on mount so SU+J images created by stock FreeBSD mount cleanly and pass stock `fsck_ffs -p` / `-f -n`.
2. **`packages/services/fs_ufs`** (package `svc_ufs`):
   - Mounts any GEOM provider (`vtbd0p2`, `gpt/rootfs`, `md0`) via `svc_geom`.
   - Uses L3 `core.page_cache` `VmObject`s for per-file data (unified `read`/`write`/`mmap` coherency) and ordered metadata write-back.
   - Implements full VFS operations: `lookup`, `read`, `write`, `create`, `mkdir`, `rmdir`, `unlink`, `rename`, `link`, `symlink` (fast inline symlinks `<= 120` bytes + block symlinks), `readlink`, `readdir`, `getattr`, `setattr` (`chmod`, `chown`, `utimens`, `truncate`), `fsync`, `statfs`, `sync`, `unmount`.
3. **`packages/lib/fs_msdos`** (package `fs_msdos`):
   - Pure Vestra BPB validator (`512`-byte sectors, `0x55AA`, FAT12/16/32 cluster-count detection, FAT table lookup/allocation, 8.3 + VFAT LFN UTF-16LE decoding/encoding).
4. **`packages/services/fs_msdos`** (package `svc_msdos`):
   - Kernel read/write VFS driver so VestraBSD can mount `/dev/vtbd0p1` (EFI System Partition) and read/write `/boot/loader.conf` or kernel files.

## Crash Consistency & Power-Cut Durability Protocol

UFS2 guarantees stock `fsck_ffs` cleanliness after sudden QEMU power cuts (`SIGKILL`) via strict ordered metadata writes + `BioCmd.flush` (`VIRTIO_BLK_T_FLUSH`) barriers + FreeBSD 16 CRC32C check-hashes + SU+J recovery:

1. **Mount:**
   - Read and validate superblock (`SBLOCK_UFS2 = 65536`, fallback `SBLOCK_PIGGY = 262144`), verify `fs_magic == 0x19540119` and `fs_ckhash` (when `FS_METACKHASH` is set).
   - If `FS_SUJ` is set and `fs_clean == 0` (or `FS_NEEDSFSCK` is set), run SU+J journal validation/recovery via `fs_ufs.suj` and reconcile CG summaries before clearing dirty journal flags.
   - On RW mount, mark `fs_clean = 0`, recompute `fs_ckhash`, write superblock, and issue `BioCmd.flush`.
2. **Ordered Metadata Mutations (strict write ordering before visibility):**
   - **File write / extend:** allocate data blocks/frags & update CG bitmap + `cg_cs` + `cg_ckhash` + superblock `fs_cstotal`/`fs_ckhash` → write data blocks + flush → write indirect blocks + flush → update inode `di_db`/`di_ib`/`di_blocks`/`di_size` + flush.
   - **Create / mkdir / symlink / link:** allocate & initialize new inode (advancing `cg_initediblk` as needed; initializing `.` / `..` directory block for `mkdir` and updating `cg_ndir`) + flush → insert directory entry into parent directory + flush → update parent `di_nlink`/mtime + CG/superblock summaries + flush.
   - **Unlink / rmdir:** remove directory entry + flush → decrement target `di_nlink` (and parent `di_nlink` for `rmdir`) + flush → if `di_nlink == 0` and open count `== 0`, free data/indirect blocks and clear inode bitmap + update CG summary/`cg_ckhash` + superblock `fs_cstotal`/`fs_ckhash` + flush.
   - **Rename:** link destination first (flushing new directory entry so the inode is never orphaned mid-crash), then unlink source and reclaim replaced target if any.
   - **Exact fragment & cluster accounting:** every fragment allocation/free updates `cg_blksfree`, `cg_frsum[]`, `cg_cs.cs_nbfree`/`cs_nffree`, `cg_clustersfree`/`cg_clustersum[]` (when `fs_contigsumsize > 0`), `cg_ckhash`, and superblock `fs_cstotal` + per-CG `fs_csp` summary array so `fsck_ffs -f -n` reports zero summary mismatches!
3. **`fsync(2)` / `sync(2)` / clean `unmount`:**
   - Flushes all dirty file pages via `core.page_cache.pcacheSync`, flushes modified inodes, CGs, `fs_csp` summary blocks, and superblock (`fs_ckhash`), sets `fs_clean = 1` on clean unmount / RO transition, and issues `BioCmd.flush`.

## Lock-Rank Ordering

- `SleepLock` per mount (`RANK_SLEEP_DEFAULT = 1`) serializes UFS2 metadata allocations/writes across 4 CPUs while permitting sleeping GEOM block I/O (`using exec_sched.Sleepable`) without holding any spinlock.
- Page cache locks (`RANK_VMOBJ = 16`) and frame locks (`RANK_FRAMES = 50`) sit strictly below VFS/mount locks.

## Verification

- **`tests/host_m3`:** unit tests + 100k+ mutation fuzzing runs over `fs_ufs` (superblock CRC32C, CG bitmaps/summaries, `DIRBLKSIZ` directory split/coalesce, SU+J segment validation) and `fs_msdos` (FAT12/16/32 BPB + LFN).
- **Bidirectional QEMU round trips with stock FreeBSD (`./vb disktest`):**
  1. Stock `makefs -t ffs` + `mkimg` GPT creates ESP + UFS2 disk → VestraBSD boots root directly from UFS2 on `virtio-blk`, creates/modifies/renames/unlinks/fsyncs files & dirs, mounts & reads/writes ESP `msdosfs` → Stock FreeBSD boots and runs `fsck_ffs -f -n` (`FILE SYSTEM IS CLEAN`, exit 0) and verifies contents → VestraBSD reads back a stock-written UFS2 file.
  2. VestraBSD writes continuously to UFS2 while QEMU is killed (`SIGKILL`) at random millisecond intervals across multiple cycles → Stock FreeBSD runs `fsck_ffs -p` + `fsck_ffs -f -n` (recovers cleanly with zero fatal errors and preserves all `fsync`'d files).

## Non-Goals

- UFS1 (`FS_UFS1_MAGIC`) write support (read-only recognition only; FreeBSD 16 defaults to UFS2).
- POSIX.1e/NFSv4 extended attributes & ACLs (M4).
- Live snapshots (`mksnap_ffs` — Track C).
