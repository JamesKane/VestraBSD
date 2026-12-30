# LLD: `process-lifecycle`

*Accepted (2026-12-30). M2. High-level design: [10 Processes and security](../design/10-process-security.md).*

**Purpose.** Manage user processes, credentials, process groups/sessions, transactional `fork`/`vfork`, static + `PT_INTERP` (`ld-elf.so.1`) + `#!` `execve`, signal delivery (`packages/lib/signals`), `_exit`, `wait4`/`wait6`, and `kenv` in zero-unsafe Vestra (`packages/services/proc/`).

## Package & Capability Boundaries

| Package | Capabilities | Responsibility |
|---|---|---|
| `packages/lib/elf` (`package name = "elf"`) | `forbid RawMemory, Mmio, Asm, Extern` | ELF64 header + `PT_LOAD`/`PT_INTERP`/`PT_PHDR`/`PT_TLS` parser (`ET_EXEC` & `ET_DYN` PIE on `amd64`/`arm64`/`riscv64`) + `#! interpreter [arg]` parser |
| `packages/lib/signals` (`package name = "signals"`) | `forbid RawMemory, Mmio, Asm, Extern` | 128-bit `SigSet`, `SigAction`, `SigState`, `sigprocmask`, uncatchable `SIGKILL`/`SIGSTOP`, default action classification, `SA_RESTART`/`SA_NODEFER`/`SA_RESETHAND` |
| `packages/services/proc` (`package name = "proc"`) | `forbid RawMemory, Mmio, Asm, Extern` | `ProcStage` state machine, process table (`MAX_PROCS = 64`), `fork`/`vfork`, `execve`, signal delivery & `sigreturn`, `_exit`, `wait4`/`wait6`, `kenv` |

## Process State Machine (`packages/services/proc`)

```vestra
module proc.table
forbid RawMemory, Mmio, Asm, Extern

public enum ProcStage {
    case free
    case making      // inside transactional fork
    case alive       // running in process tree
    case exiting     // releasing vmspace and fds
    case zombie      // exit status recorded; awaiting wait4/wait6
    case gone        // reaped
}
```

- **Locking & Ranks:**
  - `gProcLock` (`foundation.sync.SpinLock[ProcTable]`): protects process slots, PID allocation, parent/child links, process groups, sessions, controlling terminal pgrp, and zombie transitions. Never held across sleeping operations.
  - Waiting (`wait4`, `vfork` parent) uses L3 `core.exec_sched.waitSleep` (`using Sleepable`) on deterministic per-process wait channels (`wchan`) after releasing `gProcLock`.

## Transactional `fork` / `vfork`

1. Allocate a `ProcStage.making` slot, fresh PID, cloned `FdTable` (retaining open file refs and `FD_CLOEXEC` bits), cloned `VmSpace` (COW via `core.mem_vmspace.vmSpaceFork`), copied `Cred` and `SigState`, and prepare the child's initial user `TrapFrame` from the parent's syscall `TrapFrame` with:
   - Return value `0`, carry/error clear, and FreeBSD `fork` child indicator (`r1 = 1` in `rdx` / `x1` / `a1`).
2. On any allocation failure (`ENOMEM`), unwind `VmSpace`, `FdTable`, and slot cleanly with zero process-tree visibility.
3. Under `gProcLock`, attach child to parent & process group, transition to `ProcStage.alive`, and spawn the child kernel thread via `core.exec_sched.threadSpawnUser` (which enters user mode via `arch.trap.archEnterUser`).
4. For `vfork`, the parent sleeps on the child's `vfork` wait channel until the child calls `execve` or `_exit`.

## `execve` (Static ELF64 + Dynamic `PT_INTERP` + `#!` Scripts)

- Builds the entire replacement `VmSpace` before tearing down the caller's old `VmSpace`, guaranteeing `ENOENT`/`ENOEXEC`/`EACCES`/`ENOMEM` leave the caller intact.
- **Shebang (`#!`):** up to depth 4; parses `#! interpreter [optional-arg]`, prepends interpreter (+ optional arg) ahead of script path and `argv[1..]`, and restarts resolution.
- **Static & PIE ELF64:** validates `e_machine` against active ISA, maps every `PT_LOAD` segment with W^X permissions (`PF_R`/`PF_W`/`PF_X`) via `VmObject`s (copying `p_filesz` bytes and zeroing `p_memsz - p_filesz` BSS tail). For `ET_DYN` main binaries, applies load bias `0x0000_0000_0040_0000`.
- **Dynamic interpreter (`PT_INTERP`, e.g., `/libexec/ld-elf.so.1`):** loads the interpreter `ET_DYN` binary at `INTERP_BASE = 0x0000_0000_4000_0000`, sets `AT_BASE = INTERP_BASE`, `AT_PHDR`, `AT_PHENT`, `AT_PHNUM`, `AT_ENTRY = mainEntry`, and transfers initial PC to `INTERP_BASE + interp.entry`.
- **Initial FreeBSD user stack:** maps an 8 MiB stack at top of user VA below the shared page (`USER_STACK_TOP = USER_SHARED_PAGE_VA - 4096`) and populates:
  - `argc`, `argv[0..argc-1]`, `NULL`, `envp[0..envc-1]`, `NULL`, `Elf64_Auxinfo[]` (`AT_PHDR`, `AT_PHENT`, `AT_PHNUM`, `AT_PAGESZ`, `AT_FLAGS`, `AT_ENTRY`, `AT_BASE`, `AT_EXECPATH`, `AT_CANARY`, `AT_CANARYLEN`, `AT_OSRELDATE`, `AT_NCPUS`, `AT_PAGESIZES`, `AT_PAGESIZESLEN`, `AT_TIMEKEEP`, `AT_PS_STRINGS`, `AT_NULL`), `ps_strings`, 64-byte stack canary, and NUL-terminated string pool.
- Closes `FD_CLOEXEC` descriptors, resets caught signals to `SIG_DFL`, wakes `vfork` waiter, activates new `VmSpace`, and sets `TrapFrame` (`pc = entryPc`, `sp = initialSp`, `arg0 = initialSp`, `fullReturn = true`).

## Signals & `sigreturn`

- `beforeUserReturn(&tf)` checks `proc.signals.dequeueDeliverable()`:
  - `TERM`: calls `procExit(signum, signaled: true)`.
  - `STOP` / `CONT`: updates stopped state and wakes parent `wait4` if `WUNTRACED`.
  - Caught handler: builds per-ISA FreeBSD `sigframe` / `siginfo_t` / `ucontext_t` on user stack via `arch.uaccess.copyOut`, updates `tf` (`pc = handler`, `arg0 = sig`, `arg1 = &sf.si`, `arg2 = &sf.uc`, return address = `USER_SHARED_PAGE_VA + 0x200` `sigcode`, `fullReturn = true`), and applies `sa_mask` + `SA_RESETHAND`/`SA_NODEFER`.
- `SYS_sigreturn` (417) copies `ucontext_t` back via `arch.uaccess.copyIn`, restores user GPRs, PC, SP, flags, and signal mask, and returns `SysReply.justReturn`.

## `_exit` & `wait4` / `wait6`

- `_exit(status)` transitions `alive` → `exiting`, closes all open descriptors, releases `VmSpace` (switching CPU back to kernel root), then under `gProcLock` reparents all children to PID 1, sets `ProcStage.zombie` + `exitStatus`, posts `SIGCHLD` to parent, and wakes parent's `children` wait channel.
- `wait4` / `wait6` matches `pid > 0`, `pid == -1`, `pid == 0` (same pgrp), or `pid < -1` (`pgrp == -pid`), atomically reaps the first matching `zombie` (`zombie` → `gone`), or sleeps interruptibly (`WNOHANG` returns `0` immediately; `ECHILD` when no matching children exist).

## Verification

- Native host tests (`tests/host_m2`) for `packages/lib/elf` and `packages/lib/signals`.
- `check/` concurrency model for `_exit` / reparent-to-init / `wait4` race with planted bugs.
- Live FreeBSD `/rescue/init` (PID 1) spawning `/rescue/sh`, pipelines, subshells, `trap USR1`, and dynamic `/usr/bin/uname` & `/usr/bin/grep` on 4 CPUs across all 3 ISAs.
