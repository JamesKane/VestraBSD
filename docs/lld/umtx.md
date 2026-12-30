# LLD: `umtx` and 1:1 `libthr` Multithreading (`umtx`)

- **Milestone:** M4 (Multi-user)
- **Triggers:** C (Concurrency)
- **Layers:** L1 (`arch.uaccess`, `arch.asm_*`), L3 (`core.exec_sched`), L5 (`services/proc`), L6 (`contract/syscall`)
- **Zero-unsafe guarantee:** All `umtx` wait-queue logic and 1:1 process-thread management in `services/proc` and `contract/syscall` carry `forbid RawMemory, Mmio, Asm, Extern`. Only L1 `.fixups`-protected atomic user CAS and FPU/SIMD register save/restore use audited `Asm`/`Extern` in `packages/arch`.
- **Status:** Accepted (2026-12-30)

## 1. Purpose

Support unmodified FreeBSD 16 `libthr` (`pthread_create`, `pthread_join`, `pthread_mutex`, `pthread_cond`, `pthread_rwlock`, `sem_wait`, `_Thread_local` TLS) with true 1:1 SMP kernel threads across all 4 CPUs, per-thread FPU/SIMD context switching, `.fixups`-safe atomic user CAS (`archCasUserU32`), and complete `_umtx_op` wait/wake/mutex/cv/rwlock/sem2/robust-list operations.

## 2. 1:1 Multi-Threaded Process Model

```vestra
// packages/services/proc (forbid RawMemory, Mmio, Asm, Extern)
public struct ProcThread {
    public var inUse: Bool
    public var pid: UInt32
    public var lwpid: Int64            // FreeBSD lwpid_t (>= 100001)
    public var kthreadSlot: UInt16     // 1:1 L3 core.exec_sched thread slot
    public var tlsBase: UInt64         // amd64 FSBASE, arm64 TPIDR_EL0, riscv64 TP
    public var sigfastblockVa: UInt64
    public var robustListVa: UInt64
    public var robustInactVa: UInt64
    public var childTidVa: UInt64
    public var sigMask: UInt64
    public var sigPending: UInt64
    public var altStackSp: UInt64
    public var altStackSize: UInt64
    public var altStackFlags: UInt32
    public var thrWoken: Bool          // latched thr_wake(2) wakeup token
    public var exiting: Bool
    public var name: [32]UInt8
}
```

- Every process has 1..N `ProcThread` entries sharing the parent `ProcSlot`'s `vmSpaceId`, `FdTable`, `Cred`, `cwdVnode`/`rootVnode`, `SigActions`, and `RLimit`s.
- **L3 Thread association**: Each `core.exec_sched.Thread` carries `procId: UInt32`, `lwpid: Int64`, `vmSpaceId: UInt32`, `tlsBase: UInt64`, and a 512-byte aligned `FpuState` saved/restored across context switches (`archFpuSave`/`archFpuRestore`) whenever a thread enters user mode.
- **`thr_new(param, param_size)`**:
  1. Copies `struct thr_param` (`start_func`, `arg`, `stack_base`, `stack_size`, `tls_base`, `child_tid`, `parent_tid`, `flags`).
  2. Allocates a `ProcThread` with a globally unique `lwpid` (`>= 100001`), stores `lwpid` to `*parent_tid` and `*child_tid` if non-null.
  3. Builds a user `TrapFrame` (`pc = start_func`, `arg0 = arg`, `sp = (stack_base + stack_size) & ~15` with ISA-correct ABI alignment, `tls = tls_base`).
  4. Spawns a real L3 SMP thread via `exec_sched.threadSpawnUser(...)` runnable across all 4 CPUs.
- **`thr_exit(state)`**:
  1. Walks `robustListVa` (capped at 1024 entries), marking owned robust mutexes `UMUTEX_OWNER_DEAD` (`0x4000_0000`) and waking one waiter per address.
  2. If `state != 0`, stores `1` to `*state` (via `archCopyOutU64` / `archCopyOutU32`) and invokes `umtxWake(key, 1)` (FreeBSD `libthr` join handshake).
  3. If this is the last live thread in `proc`, transitions the process to `STAGE_ZOMBIE` with status 0; otherwise releases the `ProcThread` slot and exits the kernel thread.

## 3. Two-Step Arm-Before-Load `umtx` Protocol (Zero Lost Wakeups, Zero Faults Under Spinlock)

```vestra
public struct UmtxKey {
    public var spaceId: UInt64         // vmSpaceId for PRIVATE, or (objId << 32) | 1 for SHARED
    public var addr: UInt64
}
```

- Waiter table guarded by `gUmtxLock` at `RANK_UMTX` (21) — strictly below `RANK_WCHAN` (65).
- **Exact lost-wakeup-free wait protocol**:
  1. **Step A (Arm)**: Under `gUmtxLock`, allocate a waiter slot with `(key, lwpid, state = ARMED, woken = false)`; release `gUmtxLock`.
  2. **Step B (User Read / CAS)**: Outside any spinlock (page-fault safe!), read user word via `archCopyInU32` / `archCopyInU64` (or perform `.fixups`-protected `archCasUserU32` for contended mutex/rwlock/sem2 bits).
  3. **Step C (Commit or Sleep)**: Re-acquire `gUmtxLock`. If `waiter.woken == true`, a concurrent `WAKE` already fired between Step A and Step C — remove slot and return `0`. If user value `!= expected`, remove slot and return `0`. Otherwise transition `state = SLEEPING`, release `gUmtxLock`, and sleep on `WCHAN_UMTX_BASE + slotIdx` with optional relative or absolute timeout (`_umtx_time` / `timespec`).
- **`WAKE`**: Under `gUmtxLock`, scan waiters matching `key`, mark up to `nWake` waiters `woken = true`, and wake their `wchan`s.

### Supported `_umtx_op` Operations
`UMTX_OP_WAIT` (2), `UMTX_OP_WAKE` (3), `UMTX_OP_MUTEX_TRYLOCK` (4), `UMTX_OP_MUTEX_LOCK` (5), `UMTX_OP_MUTEX_UNLOCK` (6), `UMTX_OP_SET_CEILING` (7), `UMTX_OP_CV_WAIT` (8), `UMTX_OP_CV_SIGNAL` (9), `UMTX_OP_CV_BROADCAST` (10), `UMTX_OP_WAIT_UINT` (11), `UMTX_OP_RW_RDLOCK` (12), `UMTX_OP_RW_WRLOCK` (13), `UMTX_OP_RW_UNLOCK` (14), `UMTX_OP_WAIT_UINT_PRIVATE` (15), `UMTX_OP_WAKE_PRIVATE` (16), `UMTX_OP_MUTEX_WAIT` (17), `UMTX_OP_MUTEX_WAKE` (18), `UMTX_OP_MUTEX_WAKE2` (21), `UMTX_OP_SEM2_WAIT` (23), `UMTX_OP_SEM2_WAKE` (24), `UMTX_OP_ROBUST_LISTS` (26), `UMTX_OP_GET_MIN_TIMEOUT` (27), `UMTX_OP_SET_MIN_TIMEOUT` (28).

## 4. Verification

- **`check/` Model 14 (`umtx-wait-wake-requeue`)**: 3 actors (`waiter`, `waker`, `timeout_or_second_waker`) proving zero lost wakeups in the arm-before-load protocol and catching a planted load-before-arm bug.
- Cross-compiled `tests/m4/m4_suite.c` (`test_libthr_umtx`: 4-thread SMP mutex/condvar/rwlock/TLS contention) on all 3 ISAs.

## 5. Non-Goals

- Priority-protect mutex ceiling boosts across unrelated processes (ceiling value is stored and validated).
