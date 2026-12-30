# LLD: Event Notification (`kqueue`, `poll`, `select`, `inotify`) (`kqueue`)

- **Milestone:** M4 (Multi-user)
- **Triggers:** I (Shared interface), C (Concurrency)
- **Layers:** Pure `lib/event` (or `services/vfs`), L5 (`services/event`), L6 (`contract/syscall`)
- **Zero-unsafe guarantee:** `forbid RawMemory, Mmio, Asm, Extern` across all modules (0 entries in `unsafe-audit.tsv`)
- **Status:** Accepted (2026-12-30)

## 1. Purpose

Provide FreeBSD 16's unified event notification system (`kqueue`, `kqueuex`, `kevent`), `poll`/`ppoll`, `select`/`pselect`, and FreeBSD 16's native `inotify` (`__specialfd(SPECIALFD_INOTIFY)`, `inotify_add_watch_at`, `inotify_rm_watch`), with race-free concurrent registration, wakeup, and close teardown across 4 SMP CPUs.

## 2. Vestra Types & Tagged States

```vestra
// packages/services/event (forbid RawMemory, Mmio, Asm, Extern)
public enum KnoteState: UInt8 {
    case free = 0
    case active = 1
    case detaching = 2
    case dead = 3
}

public struct Knote {
    public var state: UInt8
    public var kqId: UInt32
    public var filter: Int16        // EVFILT_READ(-1), WRITE(-2), VNODE(-4), PROC(-5), SIGNAL(-6), TIMER(-7), USER(-11)
    public var ident: UInt64
    public var flags: UInt16        // EV_ADD, EV_ENABLE, EV_DISABLE, EV_ONESHOT, EV_CLEAR, EV_DISPATCH, EV_EOF
    public var fflags: UInt32
    public var data: Int64
    public var udata: UInt64
    public var ext: [4]UInt64
    public var enabled: Bool
    public var triggered: Bool      // latched for USER/VNODE/PROC/SIGNAL/TIMER
    public var fileId: UInt32       // non-owning file ID; detached on fd close
    public var vnodeId: UInt32      // target vnode for EVFILT_VNODE
    public var targetPid: UInt32    // target pid for EVFILT_PROC
    public var deadlineTicks: UInt64
    public var periodTicks: UInt64
}

public struct KqueueSlot {
    public var inUse: Bool
    public var refs: UInt32
    public var closed: Bool
    public var ownerPid: UInt32
    public var noteCount: UInt32
}
```

### Supported `kevent` Filters
- **`EVFILT_READ` (-1) / `EVFILT_WRITE` (-2)**: Pipes, console TTY, PTY master/slave, sockets (`AF_UNIX`, `lo0`, `AF_NETLINK`), `/dev/devctl`, `inotify` fds, `procdesc` fds, and regular files.
- **`EVFILT_VNODE` (-4)**: `NOTE_DELETE`, `NOTE_WRITE`, `NOTE_EXTEND`, `NOTE_ATTRIB`, `NOTE_LINK`, `NOTE_RENAME`, `NOTE_REVOKE` fired directly from `vfs.vnode` mutation hooks.
- **`EVFILT_PROC` (-5)**: `NOTE_EXIT`, `NOTE_FORK`, `NOTE_EXEC`, `NOTE_TRACK` fired from `proc.table` lifecycle hooks.
- **`EVFILT_SIGNAL` (-6)**: Tracks signal deliveries matching `ident` alongside normal signal queueing.
- **`EVFILT_TIMER` (-7)**: Supports `NOTE_SECONDS`, `NOTE_MSECONDS`, `NOTE_USECONDS`, `NOTE_NSECONDS`, `NOTE_ABSTIME`, periodic and `EV_ONESHOT` timers driven by `exec_platform.ticksNow()`.
- **`EVFILT_USER` (-11)**: `NOTE_TRIGGER`, `NOTE_FFCOPY`/`NOTE_FFAND`/`NOTE_FFOR`/`NOTE_FFLAGSMASK` user-triggered wakeups.

### FreeBSD 16 `inotify` ABI
- Created via `SYS___specialfd(SPECIALFD_INOTIFY=2, &arg, sizeof(arg))` returning a `FILE_INOTIFY` fd (respects `IN_NONBLOCK` and `IN_CLOEXEC`).
- `SYS_inotify_add_watch_at(fd, dfd, path, mask)` resolves `(fsKind, ino)` via `vfs.vnode` and inserts or updates a watch descriptor `wd >= 1`.
- VFS mutations (`create`, `unlink`, `mkdir`, `rmdir`, `rename`, `write`, `setattr`) invoke `event.inotifyEmit(fsKind, dirIno, targetIno, mask, name, cookie)` which appends exact 16-byte-header + 4-byte-padded NUL-terminated `struct inotify_event` records into each matching instance's byte ring and wakes readers / `poll` / `kqueue`.
- `SYS_inotify_rm_watch(fd, wd)` deletes the watch and enqueues `IN_IGNORED`.

### `poll` / `ppoll` / `select` / `pselect`
- Share a single unified readiness query `pollQueryFile(fileId, events)` covering pipes, TTYs, PTYs, sockets, kqueues, `inotify`, `devctl`, `procdesc`, and regular files, sleeping on a shared event wait channel (`WCHAN_EVENT_POLL`) with timeout and optional atomic signal mask swap (`ppoll`/`pselect`).

## 3. Concurrency & Lock-Rank Order

- `RANK_KQUEUE` (19) sits strictly above `RANK_VFS` (14), `RANK_PROC` (15), `RANK_FD` (16), `RANK_SOCKET` (18), and `RANK_TTY` (18), and strictly below `RANK_WCHAN` (65).
- Event producers fire notifications (`eventWakeAll()` / `kqNotifyVnode` / `kqNotifyProc` / `kqNotifySignal`) only after releasing source locks or in strict ascending rank order (`source -> RANK_KQUEUE -> RANK_WCHAN`).
- Concurrent fd close marks attached knotes `KnoteState.detaching -> dead` under `gKqueueLock`, guaranteeing zero use-after-free and zero lost wakeups.

## 4. Verification

- **`check/` Model 13 (`kqueue-registration-close`)**: 3 actors (`kevent_poller`, `event_producer`, `fd_closer`) proving zero lost wakeups and zero UAF under all interleavings, plus catching planted race bugs.
- `tests/host_m4`: unit tests for `EVFILT_USER`, `EVFILT_TIMER`, `EVFILT_VNODE`, `EVFILT_PROC`, and `inotify` record framing.
- Cross-compiled `tests/m4/m4_suite.c` (`test_kqueue`, `test_pipes_poll`, `test_inotify`) verified against stock FreeBSD oracle on all 3 ISAs.

## 5. Non-Goals

- `EVFILT_AIO` (POSIX AIO deferred to Track C5).
