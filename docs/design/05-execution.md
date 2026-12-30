# 05 Execution

**Purpose.** Schedule threads on CPUs and work on every other compute engine, provide compile-time checked execution contexts via Vestra `capability struct`s, and manage time, synchronization, and lock-free reclamation.

## What it replaces

FreeBSD's execution core (ULE scheduler, interrupt threads, `callout(9)`, `taskqueue(9)`, sleep queues, turnstiles, `epoch(9)`, `cpuset(2)`) schedules CPUs only. Accelerators schedule privately inside drivers with no shared thermal or energy model. VestraBSD keeps FreeBSD's observable CPU scheduling contract while unifying engines beneath it.

## Engines

Every compute unit is an engine with four machine-graph edges: power island, performance domain, memory view, and thermal group. Queue disciplines fall into four classes:

| Engine class | Who schedules jobs | Kernel's responsibility |
|---|---|---|
| CPU | Kernel (thread by thread) | Run queues, placement, preemption, priorities |
| Firmware-scheduled (Mali CSF, modern NVIDIA) | On-device firmware | Context admission, priority classes, timeouts, fences |
| Kernel-scheduled (older GPUs, VPU, NPU) | Kernel (job by job) | Per-context job queues, dependency fences, resets |
| Opaque (DSP running its own RTOS) | Remote firmware | Message transport, shared buffers, power |

## CPU scheduling

### Contract

- `rtprio(2)`, `nice`, POSIX scheduling classes, and `cpuset(2)` affinity and NUMA domain policies.
- `ps`, `top`, and `procstat` states, priorities, CPU IDs, runtimes, and context-switch counts ([13](13-contract.md)).
- `kern.sched.*` tunables/stats that base tools inspect.
- Interactive responsiveness and weighted CPU shares within stock ULE's measured variance.

### Internal design

- **CPU classes:** grouped by compute capacity and ISA feature set (hybrid P/E cores on Intel/ARM64, asymmetric harts on SpacemiT K3).
- **Capacity- and energy-aware placement:** incorporates live thermal ceilings from L3 Power.
- **Feature-safe placement:** threads using optional ISA extensions run only on CPUs possessing them; userland sees the intersection across the thread's allowed `cpuset`.
- **Per-CPU run queues** with ULE-style interactivity scoring as the initial policy.
- **Host-testable core:** the scheduler core is a zero-unsafe `packages/lib/sched` module (`forbid RawMemory, Mmio, Asm, Extern`) parameterized by `protocol SchedWorld` (clock, CPU mask, switch hook), allowing both host unit tests and exhaustive model checking in `check/`.

## Contexts as compile-time `capability struct`s

FreeBSD enforces "no sleeping in an interrupt or under a spinlock" at runtime via `WITNESS` and `KASSERT`. VestraBSD makes context rules compile-time checked using Vestra `capability struct` tokens (`SPEC.md` §8.1–§8.5):

| Capability struct | Held by | Permits | Guaranteed absent |
|---|---|---|---|
| `Sleepable` | Thread holding no spinlock, outside epoch/IRQ/fence-signal | Blocking mutexes, sleeping allocations, power-up | — |
| `EpochCtx` | Inside `Epoch.enter { ... }` | Lock-free epoch reads | `Sleepable` (`@without(Sleepable)`) |
| `IrqCtx` | Primary interrupt handler | Device ack, non-sleeping wakeups | `Sleepable` (`@interrupt` empty row) |
| `PinnedCtx` | Pinned to current CPU (IRQs on) | Per-CPU data, cross-CPU IPI waits | `Sleepable` |
| `MaskedCtx` | Interrupts masked locally | Per-CPU data, spinlocks | `Sleepable` |
| `FenceSignalCtx` | Fence signalling critical path | Fence completion, pre-reserved pools only | `Sleepable`, `Alloc` (`@without(Sleepable, Alloc)`) |
| `SpinCtx` | Inside `SpinLock.withLock { ... }` | Nested higher-rank spinlocks | `Sleepable` |

```vestra
module core.exec

public capability struct Sleepable      { private let token: Unit }
public capability struct IrqCtx         { private let token: Unit }
public capability struct EpochCtx       { private let token: Unit }
public capability struct FenceSignalCtx { private let token: Unit }

// A sleeping mutex lock requires `using Sleepable`:
public func withMutex[T, R, using C, throws E](
    _ lock: Mutex[T],
    _ body: sink nonescaping linear (inout T) using C throws(E) -> R
) using Sleepable, C throws(E) -> R

// A spinlock takes a callback whose row cannot receive `Sleepable` from the lock,
// and `@without(Sleepable)` guarantees nothing inside the spinlock can sleep:
public func withSpinLock[T, R, throws E](
    _ lock: SpinLock[T],
    _ body: sink nonescaping linear @without(Sleepable) (inout T) using SpinCtx throws(E) -> R
) throws(E) -> R
```

Because a `capability struct` with `private let` fields:
1. can never be constructed outside `core.exec`,
2. can never be stored in a `static` or `const` (`SPEC.md` §8.3), and
3. incurs zero runtime overhead (zero-sized capability structs are erased by Tier V ABI, `SPEC.md` §13),

calling a `using Sleepable` function from an `@interrupt` handler, spinlock, epoch read section, or fence-signalling path is a **compile error** (verified by `tests/probes/`).

### Lock order

One global rank table in `docs/lld/threads.md`. Every lock embeds a `LockRank` (with `const` generic rank validation where static, plus WITNESS-style runtime ascending-rank checks in debug builds across dynamic lock instances).

## Interrupts

- Preserves FreeBSD's split into a fast **primary handler** (`using IrqCtx`) and an optional **interrupt thread** (`using Sleepable`) so drivers ported from FreeBSD map cleanly.
- Interrupt registration belongs to a device [lease](07-lifetimes.md); ending the lease masks the line and drains active handlers in one place.
- `vmstat -i` and `hw.intr*` are rendered from unified per-vector counters.

## Timers, work, and waits

| FreeBSD | VestraBSD (Vestra) |
|---|---|
| `callout(9)` | Per-CPU timer heap. Owned `unique struct TimerGrant` tied to a lease; stopped (`sink func stop() using Sleepable`) before destruction |
| `taskqueue(9)` | Lease-owned work items (`WorkGrant`); lease teardown cancels queued items and drains running ones |
| `kthread` / `kproc` | Kernel threads joined through an owned `unique struct KThread` handle |
| Sleep queues / `cv_wait` | Typed wait queues with a `StrConst` `wmesg` reason rendered directly by `ps` / `procstat` |
| Timecounters | Graph-selected monotonic counter published to the userland shared page ([13](13-contract.md)) |

Idle CPUs run tickless (no unnecessary timer interrupts).

## Lock-free reclamation

One unified epoch/SMR mechanism serves the network stack, name cache, and routing tables. Entering an epoch section binds `EpochCtx` (`with EpochCtx = ...`) and excludes `Sleepable`; reading epoch-protected entries requires `using EpochCtx`, and returned views are `nonescaping` bounded by the epoch scope.

## Fences and multi-object locks

- A **fence** represents completion of an engine job (`.pending`, `.signalled`, `.failed(Errno)`). Its **`linear struct FenceCompleter`** must be consumed **exactly once** by `sink func signal()` or `sink func fail(_ err: Errno)` — the compiler rejects any code path that forgets to complete or fail a published fence ([09](09-accelerators.md)).
- **Wound/wait locks** (`WwMutex`) handle multi-buffer GPU submissions where two threads acquire overlapping lock sets in arbitrary order; the runtime lock-rank checker recognizes wound/wait classes.
