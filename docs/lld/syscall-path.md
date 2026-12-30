# LLD: `syscall-path`

*Accepted (2026-12-30). M2. High-level designs: [13 The FreeBSD contract](../design/13-contract.md), [10 Processes and security](../design/10-process-security.md).*

**Purpose.** Define a uniform, ABI-exact, zero-unsafe-dispatch path for every FreeBSD system call across `amd64`, `arm64`, and `riscv64`: L1 user trap entry → argument extraction → Capsicum capability-mode check → L6 zero-unsafe decode → L5 zero-unsafe service → result/errno encoding → pending signal delivery & user return.

## Architectural ABI per ISA (verified against `../freebsd-src` `4ae5cb639ea4`)

| Field | `amd64` | `arm64` | `riscv64` |
|---|---|---|---|
| Entry instruction | `syscall` (`LSTAR` + `SWAPGS`) | `svc #0` (`EC = 0x15`) | `ecall` (`scause = 8`) |
| Syscall number | `rax` | `x8` | `t0` (`x5`) |
| Arguments 0..5 (..7) | `rdi, rsi, rdx, r10, r8, r9`, then `[rsp+8..]` | `x0..x7` | `a0..a7` (`x10..x17`) |
| Success | `RFLAGS.CF = 0`, `rax` (`rdx` preserved unless pair) | `SPSR.C = 0`, `x0`, `x1` | `t0 = 0`, `a0`, `a1` |
| Error | `RFLAGS.CF = 1`, `rax = errno` | `SPSR.C = 1`, `x0 = errno` | `t0 = 1`, `a0 = errno` |
| Indirect syscalls | `0` (`syscall`), `198` (`__syscall`): shift args down by 1 | Same | Same |
| Restart (`ERESTART`) | `rip -= 2`, `r10 = rcx`, `fullReturn = true` (`iretq`) | `elr -= 4` | `sepc -= 4` |
| User `_start` entry | `rdi = initial_sp`, `rsp = initial_sp` | `x0 = initial_sp`, `sp = initial_sp` | `a0 = initial_sp`, `sp = initial_sp` |
| `fork` child return | `rax = 0`, `rdx = 1`, `CF = 0` | `x0 = 0`, `x1 = 1`, `C = 0` | `a0 = 0`, `a1 = 1`, `t0 = 0` |

## Package & Capability Boundaries

| Package | Capabilities | Responsibility |
|---|---|---|
| `packages/arch` (L1) | `RawMemory, Asm, Extern` | Module-level `asm` user trap/syscall entry & return (zero `.S` files), `.fixups` `archCopyIn`/`archCopyOut`/`archCopyInStr`, per-ISA `sigcode` bytes & `sigframe` layout encode/decode, `TSS.rsp0` / `TTBR0_EL1` / `satp` / TLS switching |
| `packages/contract/abi` (L6) | `forbid RawMemory, Mmio, Asm, Extern` | Verified `@repr(C)` FreeBSD structs, `SyscallDesc` table (`syscalls.vst`), `comptime` layout checks |
| `packages/contract/syscall` (L6) | `forbid RawMemory, Mmio, Asm, Extern` | Syscall decode, Capsicum `ECAPMODE` enforcement, L5 dispatch, `sysctl` projections, `ioctl` decode, no-silent-stub `ENOSYS` logging, PID 1 `/rescue/init` launcher |

## Entry, `uaccess`, & Return (`packages/arch`)

- **Full user `TrapFrame`:** every user-mode trap (`syscall`, `svc`, `ecall`, page fault, IRQ from user mode) saves all GPRs, user SP, PC, status/flags, TLS base (`FS_BASE` / `TPIDR_EL0` / user `tp`), `isUser`, and `fullReturn` on the thread's 16 KiB kernel stack.
- **`amd64` `sysretq` safety:** GDT places user data at `0x1b` and user 64-bit code at `0x2b` (`STAR[63:48] = 0x13` so `sysretq` loads CS `0x2b`, SS `0x23` — wait: GDT order `null(0), kcode(8), kdata(16), udata32_compat(24), udata(32), ucode64(40), tss(48)` so `STAR[63:48] = 0x18 | 3` -> `sysretq` sets `SS = 0x23`, `CS = 0x2b`!). Any modified frame (`execve`, `fork` child, signal delivery, `sigreturn`, restart) or non-canonical user `rip` (`rip >= 0x0000_8000_0000_0000`) forces `iretq` (and non-canonical `rip` posts `SIGSEGV`).
- **Safe user memory copy (`arch.uaccess`):**
  - Verifies `[userAddr, userAddr + len)` lies strictly in `< USER_MAX_VA` with no overflow.
  - Sets `SSTATUS.SUM` on `riscv64` around the copy; uses `.fixups`-registered `vb_arch_copy_user` so any unmapped/permission fault returns `errno.EFAULT` cleanly.
  - Zero-unsafe L6 callers pass safe `Span[UInt8]` / `MutSpan[UInt8]` slices (backed by zeroed `AbiZeroBuf` buffers so padding bytes never leak).

## Zero-Unsafe Syscall Dispatch (`packages/contract/syscall`)

```vestra
module contract_syscall.dispatch
forbid RawMemory, Mmio, Asm, Extern

public struct SyscallReq {
    public var number: UInt32
    public var args: [8]UInt64
}

public enum SysReply {
    case val(UInt64)
    case pair(UInt64, UInt64)
    case err(errno.Errno)
    case restart
    case justReturn
}
```

1. Extract `SyscallReq` from `arch.trap.TrapFrame` (handling indirect `0` / `198` and `amd64` stack args 6–7 via `arch.uaccess.copyIn`).
2. Look up `abi.syscalls.syscallLookup(req.number)`. Unknown numbers outside the table post `SIGSYS` and return `ENOSYS`.
3. If the process is in Capsicum capability mode and `!desc.capEnabled`, return `errno.ECAPMODE`.
4. Dispatch to the typed L5/L6 handler using `Sleepable`. Every unimplemented syscall logs once (`ENOSYS: <symbol> (<num>)`) and returns `errno.ENOSYS` — zero silent stubs.
5. Encode `SysReply` into `TrapFrame`, run `proc.beforeUserReturn(&tf)` (pending signal delivery / exit / stop), and return to L1 assembly.

## Shared Page & `sigcode`

- Mapped `PROT_RX` (user, non-global) at `USER_SHARED_PAGE_VA = USER_MAX_VA - 4096` in every process:
  - Offset `0x0000`: `struct vdso_timehands` with `th_algo = 0` (`VDSO_TH_ALGO_NONE`), advertised via `AT_TIMEKEEP`, so unmodified FreeBSD `libc`/`libsys` cleanly uses `clock_gettime`/`gettimeofday` syscalls.
  - Offset `0x0200`: per-ISA `sigcode` trampoline invoking `SYS_sigreturn` (417) with `&sf->sf_uc` in arg0.

## Non-Goals (M2)

- Fast-path vDSO TSC/CNTVCT timekeeping (M4).
- BSM audit stream emission (`auditon` / `/dev/auditpipe`, M4).

## Verification

- Native host unit tests (`tests/host_m2`) for syscall argument extraction, indirect syscall shifting, and reply encoding.
- Differential execution (`./vb compare tests/oracle/shell.sh` and `./vb compare tests/oracle/diff_calls.sh`) matching stock FreeBSD 16.0-CURRENT across all 3 ISAs.
