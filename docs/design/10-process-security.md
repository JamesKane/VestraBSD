# 10 Processes and security

**Purpose.** Provide processes, threads, signals, credentials, terminals, and FreeBSD's security subsystems (jails, Capsicum, MAC, audit, resource limits) with algebraic state types and compiler-enforced authorization capabilities.

## What it replaces

FreeBSD's `struct proc` and `struct thread` pack orthogonal states into flag bitmasks (`p_flag`, `p_flag2`, `td_flags`) guarded by multiple locks, while privilege, jail, Capsicum, MAC, and audit checks are invoked manually across hundreds of call sites. VestraBSD preserves every userland-observable semantic while expressing process/thread states as exhaustive enums and authorization as an unforgeable `capability struct AuthToken`.

## Processes and threads

```vestra
module services.process
forbid RawMemory, Mmio, Asm, Extern

public enum ProcStage {
    case making                             // inside fork transaction
    case alive
    case exiting                            // single final thread tearing down
    case zombie(status: Int32, rusage: Rusage)
    case gone                               // reaped
}

public enum ThreadState {
    case runnable
    case running(cpu: CpuId)
    case sleeping(wchan: UInt64, wmesg: StrConst, interruptible: Bool)
    case blocked(lockId: LockId)            // lock wait with priority inheritance
    case suspended
    case exited
}
```

- **Transactional `fork`:** `fork`, `vfork`, `rfork`, `pdfork`, and `thr_new` either commit completely or unwind cleanly on `Errno.nomem` (`defer` and deterministic reverse-order `deinit` guarantee zero partial leaks).
- **Process tree:** protected by one ranked spinlock held briefly for pointer links (reapers, parents, process groups, sessions, debuggers can span unrelated subtrees).
- **Exit and wait:** exit follows the lease gate-and-drain order ([07](07-lifetimes.md)); `wait6`, `SIGCHLD`, process descriptors, and `procctl` reapers match stock.
- **`umtx` and `libthr`:** typed wait keys, edge-parsed robust mutex lists, and model-checked wakeup races.
- **ELF64 execution:** `packages/lib/elf` (`forbid RawMemory, Mmio, Asm, Extern`, host-fuzzed) loads binaries, interpreters, `#!` scripts, auxiliary vector, and FreeBSD's shared page using `Span.loadAs[T]`.
- **Signals:** `packages/lib/signals` implements FreeBSD's delivery state machine (masks, pending sets, `siginfo`, alternate stacks, `SA_RESTART`, `sigfastblock`, stop/continue) as pure host-testable Vestra verified against a recorded oracle case table. Per-ISA signal frames match FreeBSD's headers byte-for-byte.

## Credentials and structural authorization

`Cred` is immutable and reference-counted (`Arc[Cred]`), carrying UIDs/GIDs, jail pointer, MAC label slots, login class, and audit identity.

Every privileged operation requires an explicit **`capability struct AuthToken`** minted exclusively by `authorize` (`private` fields + `capability struct` barred from `static`/`const` and `as` forgery, closing Sky1 hazard E01):

```vestra
public capability struct AuthToken {
    private let action: PrivAction
}

public func authorize(
    _ action: PrivAction,
    cred: Cred,
    obj: ObjLabel?
) throws(Errno) -> AuthToken
```

`authorize` evaluates in FreeBSD's exact order: base privilege → jail policy → registered `MacPolicy` protocols → audit record emission. Internal service functions take `using AuthToken` (or an explicit `AuthToken` parameter) so forgetting to authorize is a **compile error**.

## Jails

- Nested jail tree with typed parameter tables (`jail_set`, `jail_get`, `jail(8)`, `jls`, `jexec`), per-jail root vnode, hostname, IP addresses or full VNET instance ([12](12-network.md)).
- Jail removal is a standard gate-and-drain ending ([07](07-lifetimes.md)).
- **Enforced visibility:** L6 projections (`ps`, `sysctl`, `netstat`, `mount`) can iterate processes, sockets, and mounts *only* through credential-filtered iterators (`forEachVisible(to: cred, ...)`); unfiltered iterators remain `internal` to `services.process` and cannot be reached from L6 (closed modules, `SPEC.md` §6.1).

## Capsicum

- Descriptor table lookup (`fdLookup(fd, requiring: rights, ioctl: cmd)`) takes required `CapRights` and returns `FileRef` only if the descriptor holds those rights; unchecked lookup is not exported.
- Capability mode (`CAP_ENTER`) is enforced in L6 dispatch using capability-allowed flags generated directly from FreeBSD's `syscalls.master` so the two cannot drift.

## MAC, audit, limits, and terminals

- **MAC:** policies implement `protocol MacPolicy` into `authorize` and claim fixed label slots on objects.
- **Audit:** BSM records emitted at L6 decode/encode using event IDs generated from `syscalls.master`, exposed via `auditon` and `/dev/auditpipe`.
- **Limits:** `setrlimit`, `rctl`/`racct`, and login classes are enforced directly at each resource grant point.
- **Terminals:** line discipline, PTYs, `termios`, sessions, and job control live here, tested character-for-character against stock FreeBSD.
