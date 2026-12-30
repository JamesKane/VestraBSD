# LLD: `threads`

*Accepted (2026-12-30). Milestone M1. High-level design: [05 Execution](../design/05-execution.md).*

**Purpose.** Implement SMP kernel threads, callee-saved context switching, preemptive tickless scheduling, wait queues, per-CPU timers, priority-inheriting sleep locks, compile-time execution contexts (`Sleepable`, `IrqCtx`), WITNESS runtime lock-rank checking, and 4-CPU secondary startup on `amd64`, `arm64`, and `riscv64`.

## Lockless-thread concurrency invariants

Threads have **no per-thread lock**. Three atomics resolve every scheduler race and are verified by the stateless model checker (`check/`):

| Atomic field | Protects | Invariant |
|---|---|---|
| `onCpu: Atomic[UInt32]` | Kernel stack ownership across switches | While `onCpu != CPU_NONE`, only that CPU may pick the thread; cleared with `.release` in `finishSwitch` *after* leaving its stack; work-stealers load with `.acquire` |
| `waitState: Atomic[UInt32]` | Wakeup vs timeout race (`NONE`, `WAITING`, `WOKEN`, `TIMED_OUT`) | Single `.acqRel` CAS from `WAITING` determines the unique winner who calls `makeReady` |
| `queuedOn: Atomic[UInt32]` | Priority change while queued | Updated only under that run queue's spinlock; `setPriority` and `enqueue` pair `.seqCst` store/load of `priority` and `queuedOn` (Dekker ordering) |

## Execution context capabilities (`core.exec`)

- `Sleepable` (`capability struct` in `core.exec`): minted only on thread entry (`withSleepable`) and never inside `@interrupt` handlers or `SpinLock.withLock`. Every blocking operation (`sleepLock.lock`, `waitSleep`, `threadJoin`, `sleepMs`) declares `using Sleepable`.
- `IrqCtx`: held exclusively by primary interrupt dispatch (`handleIrq`), which has no `Sleepable` in scope.
- `pin()` / `unpin()` increment/decrement `currentThread.pinCount` (keeping IRQs enabled so TLB shootdown IPIs are serviced while preventing thread migration). Dropping `pinCount` to 0 checks `needsResched`.

## Thread lifecycle & scheduling (`packages/core/src/exec/`)

- Fixed table of kernel `Thread` slots (`MAX_THREADS = 128`, TIDs starting at `100001`; `boot` thread is `100000`; per-CPU idle threads are `0..MAX_CPUS-1`) allocated cleanly without relying on large non-copyable repeat literals (`@noinit` static backing + explicit init).
- Each `Thread` holds `RefCount`, `tid`, 20-byte name, 32 KiB guarded `stackTop`, `savedSp`, `basePriority`, atomic `priority` (`0..255`, lower = higher urgency), `pinCount`, `cpuBinding`, `onCpu`, `waitState`, `queuedOn`, `timerDeadline`, `timerCpu`, and separate intrusive indices for run-queue, wait-list, lock-waiter, and dead-reaper lists (never aliasing!).
- Exiting threads transition to `ThreadState.dead` with interrupts masked, switch away, and `finishSwitch` pushes them onto the reaper queue; the high-priority `reaper` kernel thread frees their 32 KiB stack slot and releases the final reference.
- Per-CPU run queues (rank 80 spinlock; when acquiring two run queues for work-stealing, always lock lower `cpuId` first).
- On `arm64`, `.seqCst` wake/idle signaling stores are followed by explicit `dmb ish` (`archFenceAfterSeqCst`) to prevent QEMU-TCG store/load reordering lost wakeups.
- **Random-preemption test mode (`schedSetRandomPreempt(enabled, seed)`):** deterministic xorshift64 PRNG forces yields on spinlock releases and timer ticks and randomizes ready-thread selection to stress interleavings.

## Wait lists & per-CPU tickless timers

- `WaitList` is embedded inside a caller's spinlock-protected data so predicate check and enqueue happen atomically under one lock.
- `waitSleep(lock, waitList, deadlineTicks) using Sleepable`: enqueues current thread, arms per-CPU timer min-heap (rank 70) if `deadlineTicks != 0`, unlocks keeping IRQs masked, calls `reschedule(.block)`, and cleans up timer or wait-list membership upon return.
- Hardware timers: HPET monotonic counter + calibrated LAPIC one-shot (`amd64`), ARM Generic Virtual Timer `CNTVCT_EL0`/`CNTV_CVAL_EL0` (`arm64`), and OpenSBI `TIME` + `rdtime` (`riscv64`).

## Sleep locks & priority inheritance (`core.exec.sleeplock`)

- `SleepLock`: single `Atomic[UInt64]` word holding `(ownerIdx << 1) | CONTESTED_BIT` (`0` = unlocked, `ownerIdx = threadIdx + 1`).
  - Uncontested lock/unlock: single `.acquire` / `.release` CAS.
  - Contested lock (`using Sleepable`): bounded spin while uncontested bit is clear, then takes global **lending** spinlock (rank 60), sets contested bit, links waiter onto lock's waiter list, propagates highest priority along the `waitingLock -> owner` chain (panicking with full cycle report on deadlock), and blocks.
  - Contested unlock: under lending lock, hands ownership directly to the highest-priority waiter, transfers remaining waiters, recomputes both threads' effective priorities, and wakes the new owner.

## WITNESS runtime lock-rank table (`core.exec.rank`)

Checked on every spinlock and sleep-lock acquisition via `vb_platform_lock_check_acquire` / `release`:

| Rank | Lock |
|---|---|
| `1..9` | Sleep locks (all `< 10`; acquiring requires `using Sleepable` and zero held spinlocks) |
| `10` | Dynamic kernel address space (`kspace`) |
| `20` | Kernel page tables |
| `30` | Default object / wait-list lock |
| `40` | Slab zone |
| `46` | Magazine depot |
| `50` | Physical frame buddy |
| `60` | Priority lending |
| `70` | Per-CPU timer heap / external IRQ table |
| `80` | Per-CPU run queue (multiple: lower `cpuId` first) |
| `90` | All-threads / reaper list |
| `100` | Serial console / log |

## Secondary CPU startup (`core.exec.platform`)

Walks `machine.Graph.startOrder` to map INTC/timer/console MMIO windows, initializes CPU 0 traps + INTC + timer + WITNESS + reaper thread, and brings up CPUs `1..N-1` sequentially (SIPI on `amd64`, PSCI `CPU_ON` on `arm64`, SBI HSM `hart_start` on `riscv64`), waiting up to 2 seconds per AP for `cpuOnline[cid] == 1` before enabling shootdowns across all online CPUs.

## Verification

- Stateless model checker (`check/`) verifies 4 execution protocols (`on_cpu` switch vs steal, wakeup vs timeout CAS, priority change vs enqueue under weak memory, contested sleep-lock handoff) and catches 100% of planted bugs.
- In-kernel 4-CPU SMP self-tests run on all 3 ISAs in both `normal` and `random-preempt+fail-inject` modes, testing concurrent thread spawning/joining, preemption across all 4 CPUs, wait lists + timeouts, sleep-lock contention + priority inheritance boost/restore, WITNESS rank ordering, and cross-CPU TLB shootdowns.
