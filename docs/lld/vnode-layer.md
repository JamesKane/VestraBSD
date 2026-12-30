# LLD: `vnode-layer`

*Accepted (2026-12-30). M2. High-level design: [11 Files and storage](../design/11-storage.md).*

**Purpose.** Provide the zero-unsafe VFS interface (`VnodeState`, `VnodeKind`, path resolution), Capsicum-checked file descriptor tables (`FdTable`), `tmpfs` (populated from `loader.efi`'s preloaded `mfs_root` `rootfs.tar` via `packages/lib/archive`), `devfs`, pipes, and the line-disciplined kernel console TTY — all strictly `forbid RawMemory, Mmio, Asm, Extern`.

## Package & Capability Boundaries

| Package | Capabilities | Responsibility |
|---|---|---|
| `packages/lib/archive` (`package name = "archive"`) | `forbid RawMemory, Mmio, Asm, Extern` | POSIX ustar & PAX tar parser (regular files, dirs, hardlinks, symlinks, extended `path`/`linkpath`/`size`, strict bounds checking) |
| `packages/services/vfs` (`package name = "vfs"`) | `forbid RawMemory, Mmio, Asm, Extern` | `VnodeState` table, path resolution, Capsicum `FdTable`, `tmpfs` (backed by L3 `VmObject` handles), `devfs`, 16 KiB pipes, console TTY line discipline |

## Vnode Lifecycle (`packages/services/vfs`)

```vestra
module vfs.vnode
forbid RawMemory, Mmio, Asm, Extern

public enum VnodeState {
    case free
    case making
    case active
    case cached
    case reclaiming
    case dead
}

public enum VnodeKind {
    case reg   // regular file (backed by core.mem_vmobj VmObjId)
    case dir   // directory
    case lnk   // symbolic link
    case chr   // character device (devfs)
    case fifo  // pipe / FIFO
}
```

- Every vnode is addressed by a `UInt32` `VnodeId` (zero raw pointers inside L5!), carrying `state`, `kind`, `useCount`, `nlink`, `mode`, `uid`, `gid`, `size`, `ino`, `devNodeKind` (for `devfs`), `vmObjId` (unified page cache for `tmpfs` regular files), and directory/symlink payload.
- Stage transitions (`making` → `active` ↔ `cached` → `reclaiming` → `dead`) are serialized by `gVfsLock` (`foundation.sync.SpinLock`) and model-checked in `check/`.

## Path Resolution

- Resolves `/` root, relative `cwd` or `dirfd` (`AT_FDCWD`), `.` and `..` (clamping `..` at root and enforcing `O_RESOLVE_BENEATH`), mountpoint crossing (`/dev` → `devfs`), and symlink expansion up to 32 hops (`errno.ELOOP`).
- Preserves exact FreeBSD error precedence: `ENOENT`, `ENOTDIR` (trailing slash or component traversal on non-dir), `EISDIR` (writing/unlinking dir), `EEXIST`, `ENOTEMPTY`, `EXDEV`, `ENAMETOOLONG`.

## Descriptors & Capsicum Rights

- Every process owns an `FdTable` (up to `MAX_FDS = 64` open descriptors) mapping integer `fd` → `(fileId: UInt32, fdFlags: UInt32, rights: CapRights)`.
- `fdLookup(fdt, fd, requiring: neededRights)` is the sole exported lookup function; missing rights return `errno.ENOTCAPABLE` cleanly, and `capRightsLimit` narrows rights monotonically.
- Open `FileDesc` kinds: `FILE_VNODE` (seek offset + open flags), `FILE_PIPE_RD` / `FILE_PIPE_WR`, `FILE_TTY`.

## M2 Filesystems & IPC

- **`tmpfs` + `packages/lib/archive`:**
  - At boot, L3 hands L5 read chunks of the `loader.efi`-preloaded `mfs_root` `rootfs.tar` buffer; `archive` streams tar headers into `tmpfs`, creating directories, regular files (stored inside L3 `VmObject`s so `read`/`write`/`pread`/`ftruncate`/`mmap` share one coherent page-backed store!), symlinks, and **hardlinks** (critical for FreeBSD `/rescue/*` sharing one 14 MiB binary inode!).
  - Supports `open`/`openat` (`O_CREAT`/`O_TRUNC`/`O_APPEND`/`O_EXCL`/`O_DIRECTORY`/`O_NOFOLLOW`/`O_CLOEXEC`), `read`/`write`/`pread`/`pwrite`/`lseek`/`ftruncate`, `stat`/`fstat`/`fstatat`/`lstat`, `getdirentries` (FreeBSD `struct dirent` ABI), `mkdir`/`rmdir`/`unlink`/`rename`/`link`/`symlink`/`readlink`, `chmod`/`chown`/`access`/`umask`, `realpath` (`__realpathat`).
- **`devfs` (mounted at `/dev`):**
  - `/dev/console`, `/dev/ttyu0`, `/dev/tty` (controlling terminal alias), `/dev/null`, `/dev/zero`, `/dev/random`, `/dev/urandom`, `/dev/fd/{0..63}`.
- **Pipes (`pipe2`):**
  - 16 KiB ring buffer (backed by a 4-page `VmObject` or kernel buffer) with reader/writer counts, blocking read/write via `core.exec_sched.waitSleep` (`using Sleepable`), `O_NONBLOCK`, `EOF` on last writer close, `SIGPIPE` + `errno.EPIPE` on write with zero readers, and `poll`/`select` readiness.
- **Console TTY (`vfs.tty`):**
  - Full FreeBSD `struct termios` line discipline (`ICANON`, `ECHO`, `ECHOE`, `ISIG`, `ICRNL`, `OPOST`, `ONLCR`), canonical editing (`\x7f`/`\x08` backspace erasing with `\b \b`), `Ctrl-C` (`0x03`) posting `SIGINT` to foreground process group (`fgPgrp`) and echoing `^C\r\n`, `Ctrl-D` (`0x04`) flushing canonical line or signaling EOF, `winsize` (80×24 default), and `TIOCGETA`/`TIOCSETA`/`TIOCSETAW`/`TIOCSETAF`/`TIOCGWINSZ`/`TIOCSWINSZ`/`TIOCGPGRP`/`TIOCSPGRP`/`TIOCSCTTY` ioctls.
  - UART RX input polled/woken from timer ticks and UART RX interrupts across all 3 ISAs (COM1 on `amd64`, PL011 on `arm64`, 16550 MMIO on `riscv64`).

## Non-Goals (M2)

- Disk-backed UFS2 / GEOM / pageout shrinkers (M3).
- Lock-free epoch name cache / PTYs / `kqueue` vnode filters (M3/M4).

## Verification

- Native host tests (`tests/host_m2`) for `packages/lib/archive` (regular files, dirs, hardlinks, symlinks, pax extended paths, truncated/corrupt tars).
- `check/` concurrency model for vnode lifecycle (`active` ↔ `cached` ↔ `reclaiming`) with planted bugs.
- Live FreeBSD `/rescue/sh` tests (`./vb compare tests/oracle/shell.sh`, `./vb compare tests/oracle/diff_calls.sh`, and `./vb interactive`) on 4 CPUs across all 3 ISAs.
