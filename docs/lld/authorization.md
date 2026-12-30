# LLD: Credentials, Structural Authorization, and Capsicum (`authorization`)

- **Milestone:** M4 (Multi-user)
- **Triggers:** I (Shared interface)
- **Layers:** L5 (`services/proc/auth.vst`, `services/vfs/fd.vst`), L6 (`contract/syscall`)
- **Zero-unsafe guarantee:** `forbid RawMemory, Mmio, Asm, Extern` across all modules (0 entries in `unsafe-audit.tsv`).
- **Status:** Accepted (2026-12-30)

## 1. Purpose

Enforce FreeBSD credentials (`uid`/`euid`/`svuid`, `gid`/`egid`/`svgid`, supplementary groups up to 64, `loginclass`, `issetugid`, `rlimits`), structural authorization tokens (`AuthToken` minted exclusively by `authorize`), full Capsicum sandboxing (`cap_enter`, `cap_getmode`, `cap_rights_limit`, `cap_rights_get`, `cap_ioctls_limit`, `cap_fcntls_limit`, `pdfork`/`pdgetpid`/`pdkill`), and credential-filtered visibility iterators across L5 and L6.

## 2. Vestra Types

```vestra
// packages/services/proc/src/auth.vst (forbid RawMemory, Mmio, Asm, Extern)
public enum PrivAction: UInt16 {
    case none = 0
    case procSetCred = 1
    case procSignal = 2
    case procDebug = 3
    case procLimit = 4
    case procPriority = 5
    case vfsMount = 6
    case vfsChroot = 7
    case vfsChown = 8
    case vfsAdmin = 9
    case netAdmin = 10
    case sysctlWrite = 11
    case reboot = 12
    case kldLoad = 13
}

// Opaque value token whose constructor is private to `proc.auth`.
// Privileged L5 entry points require an `AuthToken`, making unchecked
// privilege escalation a compile-time type error.
public struct AuthToken {
    private let action: PrivAction
    private let actorEuid: UInt32
    public func kind() -> PrivAction { self.action }
}

public struct Cred {
    public var uid: UInt32
    public var euid: UInt32
    public var svuid: UInt32
    public var gid: UInt32
    public var egid: UInt32
    public var svgid: UInt32
    public var ngroups: UInt32
    public var groups: [64]UInt32
    public var jailId: UInt32
    public var issetugid: Bool
    public var loginclass: [32]UInt8
    public var loginclassLen: Int
}
```

### Credential Transitions & `authorize`
```vestra
public func authorize(
    action: PrivAction,
    cred: Cred,
    targetUid: UInt32
) throws(errno.Errno) -> AuthToken
```
- Evaluates in FreeBSD order: (1) root (`euid == 0`) or owner (`euid == targetUid` where permitted by action) → (2) jail scope check (`jailId == 0` for host-only actions) → (3) future MAC hook → (4) returns `AuthToken`.
- `setuid`/`seteuid`/`setreuid`/`setresuid`/`setgid`/`setegid`/`setregid`/`setresgid`/`setgroups`/`setloginclass` validate FreeBSD POSIX/BSD rules, require `authorize(.procSetCred, ...)` for non-root privilege elevation, and update `Cred` atomically under `gProcs`.
- `execve` latches `issetugid = true` whenever `uid != euid || gid != egid` or setuid/setgid mode bits elevate credentials.

## 3. Capsicum Enforcement

- **Capability Mode (`cap_enter` / `cap_getmode`)**:
  - `ProcSlot.capMode` transitions monotonically `false -> true`, is inherited across `fork`/`vfork`/`pdfork`, preserved across `execve`, and can never be cleared.
  - L6 syscall dispatch checks the generated `abi.syscalls.syscallCapAllowed(num)` table (extracted from FreeBSD `syscalls.master` `SYF_CAPENABLED`) **before** invoking any handler; disallowed syscalls immediately return `errno.ECAPMODE`.
  - VFS `lookupAt`: when `capMode` is active, `AT_FDCWD` or leading `'/'` throws `errno.ECAPMODE`, and any `'..'` traversal above the base `dirfd` throws `errno.ENOTCAPABLE`.
- **Per-Descriptor Rights (`FdSlot`)**:
  - Carries FreeBSD 128-bit `cap_rights_t` (`rightsLo: UInt64`, `rightsHi: UInt64`, initialized to full rights), `fcntlRights: UInt32` (`CAP_FCNTL_ALL`), and an optional 16-entry `ioctl` allowlist (`ioctlLimited: Bool`, `allowedIoctls: [16]UInt64`).
  - `cap_rights_limit`, `cap_fcntls_limit`, and `cap_ioctls_limit` enforce strict monotonicity — attempting to widen any right throws `errno.ENOTCAPABLE`.
  - Every descriptor operation checks required `CAP_*` / `CAP_FCNTL_*` / ioctl allowlist bits and throws `errno.ENOTCAPABLE` on mismatch.
- **Process Descriptors (`pdfork`, `pdgetpid`, `pdkill`)**:
  - `pdfork(&fd, flags)` forks a child and returns a `FILE_PROCDESC` fd with `CAP_PDGETPID | CAP_PDKILL | CAP_PDWAIT`.
  - Closing the last ref to a `FILE_PROCDESC` without `PD_DAEMON` delivers `SIGKILL` to the child; `poll`/`kqueue` reports `POLLHUP` / `EV_EOF` on child exit.

## 4. Credential-Filtered Visibility Iterators

- `proc.table.procForEachVisible(viewer: Cred, visit: nonescaping (ProcSnapshot) -> Bool)` is the sole iterator exposed to L6 `sysctl` projections (`kern.proc.*`). L6 never accesses raw process slots directly.

## 5. Verification

- `tests/host_m4`: unit tests for `authorize`, monotonic Capsicum rights narrowing, and `setuid`/`setresuid` rules.
- Cross-compiled `tests/m4/m4_suite.c` (`test_capsicum`) plus stock `login` / `su` / `id` verified on all 3 ISAs.

## 6. Non-Goals

- Multi-jail nested VNET and MAC policy modules (Tracks C1–C2).
- BSM `/dev/auditpipe` binary stream (Track C2; `auditon` returns `ENOSYS` cleanly as stock when audit is not active).
