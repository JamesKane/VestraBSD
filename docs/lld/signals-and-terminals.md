# LLD: Signals, Job Control, Sessions, Terminals, and PTYs (`signals-and-terminals`)

- **Milestone:** M4 (Multi-user)
- **Triggers:** C (Concurrency), P (Structural port)
- **Layers:** Pure `lib/signals`, L5 (`services/proc`, `services/vfs`), L6 (`contract/syscall`)
- **Zero-unsafe guarantee:** `forbid RawMemory, Mmio, Asm, Extern` across all L5/L6/`lib` modules (0 entries in `unsafe-audit.tsv`)
- **Status:** Accepted (2026-12-30)

## 1. Purpose

Extend M2's signal delivery and console TTY into full FreeBSD 16 multi-user job control, sessions, process groups, controlling terminals (`/dev/tty`, `/dev/ctty`), console & virtual terminal device nodes (`/dev/console`, `/dev/ttyu0`, `/dev/ttyv0`..`/dev/ttyv7`), pseudo-terminals (`posix_openpt`, `/dev/pts/N`, `TIOCPTMASTER`, `FIODGNAME`, `revoke`), `sigfastblock`, `sigaltstack`, `sigsuspend`/`sigtimedwait`/`sigwaitinfo`, `setitimer`/`getitimer`, and `getcontext`/`setcontext` — all in zero-unsafe Vestra.

## 2. Vestra Types & Tagged States

```vestra
// packages/lib/signals (forbid RawMemory, Mmio, Asm, Extern)
public enum PgrpState: UInt8 {
    case active = 0
    case orphaned = 1
    case gone = 2
}

// packages/services/proc (forbid RawMemory, Mmio, Asm, Extern)
public struct Session {
    public var inUse: Bool
    public var sid: UInt32
    public var leaderPid: UInt32
    public var cttyKind: UInt8      // 0=none, 1=console, 2=pty, 3=vt
    public var cttyUnit: UInt32
    public var login: [32]UInt8
    public var loginLen: Int
}

// packages/services/vfs/src/pty.vst (forbid RawMemory, Mmio, Asm, Extern)
public struct PtySlot {
    public var inUse: Bool
    public var unit: UInt32         // /dev/pts/<unit>
    public var masterRefs: UInt32
    public var slaveRefs: UInt32
    public var revoked: Bool
    public var termios: tty.Termios
    public var winsize: tty.WinSize
    public var fgPgrp: UInt32
    public var sessionId: UInt32
    public var editBuf: [256]UInt8
    public var editLen: Int
    public var inq: [1024]UInt8     // master -> slave (after line discipline)
    public var outq: [4096]UInt8    // slave -> master (plus echo bytes)
}
```

### Signal Delivery & Thread Targeting
- **Signal dispositions (`SigActions`)** are shared process-wide in `ProcSlot`.
- **Per-thread state (`ProcThread`)**: each 1:1 thread owns its own `sigMask`, `sigPending`, `altStack` (`ss_sp`, `ss_size`, `ss_flags`), and `sigfastblockVa`.
- **Process-directed signals** (`kill`, `killpg`, `pdkill`) scan the process's live threads for one that does not mask the signal, enqueue on that thread (or on the process shared pending mask if all mask it), and wake blocked sleep waiters (`waitWakeInterruptible`).
- **Thread-directed signals** (`thr_kill`, `thr_kill2`, synchronous faults) target that specific `lwpid`.
- **Stop / Continue**: `SIGSTOP`, `SIGTSTP`, `SIGTTIN`, `SIGTTOU` transition the process to `STAGE_STOPPED`, record `stopSig`, notify the parent (`SIGCHLD` + wake `wait4`/`wait6` with `WUNTRACED`), and suspend user return until `SIGCONT`. `SIGCONT` clears pending stop signals, transitions `STAGE_STOPPED -> STAGE_ALIVE`, sets `continued = true` (observable via `WCONTINUED`), and wakes all stopped threads.
- **`sigfastblock`**: `SIGFASTBLOCK_SETPTR` (1), `SIGFASTBLOCK_UNBLOCK` (2), `SIGFASTBLOCK_UNSETPTR` (3). Before delivering an asynchronous signal on return to user mode, L6 reads the user `UInt32` at `sigfastblockVa` via `archCopyInU32`; if non-zero (`blockCount > 0`), writes `word | SIGFASTBLOCK_PEND` (`0x1`) back via `archCopyOutU32` and defers delivery until `SIGFASTBLOCK_UNBLOCK`.

## 3. Terminals & PTYs

- **Console & virtual terminals**:
  - `/dev/console` and `/dev/ttyu0` share the serial console `TtyState` so `/sbin/init`, `/etc/ttys`, and `/usr/libexec/getty` attach seamlessly.
  - `/dev/ttyv0`..`/dev/ttyv7` are headless VT TTY nodes accepting `termios`, `TIOCGWINSZ`/`TIOCSWINSZ`, `TIOCSCTTY`, `TIOCGPGRP`/`TIOCSPGRP`, and `revoke` without blocking or spinning.
  - `/dev/tty` and `/dev/ctty` resolve dynamically to the caller's `session.ctty`; if none is attached, `open` throws `errno.ENXIO`.
- **PTYs (`posix_openpt` + `/dev/pts/N`)**:
  - `posix_openpt(flags)` allocates a `PtySlot` unit `N`, publishes `/dev/pts/N` dynamically in `devfs`, and returns a `FILE_PTY_MASTER` fd.
  - `TIOCPTMASTER` (`0x2000741c`) succeeds on `FILE_PTY_MASTER` and throws `errno.EINVAL` on all other fds (used by `ptsname(3)`, `grantpt(3)`, `unlockpt(3)`).
  - `FIODGNAME` (`0x80106678`) returns `"pts/<N>"` on PTY master/slave, `"ttyu0"` on console/ttyu0, `"ttyv<N>"` on VTs.
  - Slave writes append into `pty.outq` (applying `OPOST | ONLCR` if enabled) and wake master readers + kqueue `EVFILT_READ`. Master writes run through canonical/raw line discipline (`ICANON`/`ISIG`/`ECHO`/`ECHOE`/`ICRNL`), echoing into `pty.outq` and waking slave readers + kqueue `EVFILT_READ`.
  - Closing the last master ref sends `SIGHUP` to `pty.fgPgrp`, wakes slave readers with EOF, and frees the slot once both master and slave refs reach 0.
  - `revoke(path)` marks the target TTY/PTY revoked, sends `SIGHUP` to its session, wakes blocked readers with EOF, and allows `getty`/`init` to reopen cleanly.

## 4. Lock-Rank Order & `@without` Promises

- `RANK_PROC` (15) < `RANK_TTY` (18) < `RANK_KQUEUE` (19) < `RANK_WCHAN` (65).
- Signal callbacks (`Ctrl-C` `SIGINT`, `Ctrl-\` `SIGQUIT`, `Ctrl-Z` `SIGTSTP`, master close `SIGHUP`) always release `gTty`/`gPtys` locks **before** invoking `procKillPgrp`.
- `ttyPollRx` executes in IRQ context (`@without(Sleepable)`).

## 5. Verification

- `tests/host_m4`: unit tests for `lib/signals` stop/continue, `SA_RESTART`, `sigfastblock`, and job-control transitions.
- Cross-compiled `tests/m4/m4_suite.c` (`test_signals`, `test_pty`) plus stock `/usr/bin/script`, `/usr/libexec/getty`, `/usr/bin/login`, `/usr/bin/su` on all 3 ISAs.

## 6. Non-Goals

- Graphical `vt(4)` framebuffer rendering (Track G1).
- Hardware serial modem flow control beyond `termios` state preservation.
