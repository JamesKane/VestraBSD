# LLD: `leases`

*Accepted on 2026-12-30.* M3. High-level designs: [07 Leases and lifetimes](../design/07-lifetimes.md), [08 Drivers](../design/08-drivers.md).

**Purpose.** Define `Gate`, `linear nonescaping struct GateGuard`, rank-2 generative `[Brand]` device handles, the per-driver `Lease` ledger, typed resource grants (`regs`, `irq`, `timer`, `work`, `dma`, `child`, `pub`), and the single ten-step ending sequence shared by orderly detach, hot-unplug, hung hardware, parent teardown, and shutdown. Every L4 driver is written against this interface under `forbid RawMemory, Mmio, Asm, Extern` and has zero entries in `unsafe-audit.tsv`.

## Package Boundaries & `forbid`

- **`packages/lib/lease`** (package `lease_core`, `forbid RawMemory, Mmio, Asm, Extern`): pure Vestra `Gate`, `GateGuard`, ledger state machine, and ten-step ending orchestrator parameterized over `protocol LeaseWorld`. Runs identically in the kernel, host unit tests, and `check/`.
- **`packages/core/src/lease.vst`** (module `core.lease`): concrete kernel `Lease` registry implementing `LeaseWorld`, binding MMIO mapping (`core.mem_kspace`), external IRQ registration (`core.exec_platform`), DMA settlement (`core.dma`), and rank-2 `[Brand]` device branding.

## Vestra Types and State Machine

```vestra
module lease_core
forbid RawMemory, Mmio, Asm, Extern

public enum LeaseState: UInt8 {
    case making   = 0   // driver make() running; no external calls yet
    case starting = 1   // driver start() running; IRQs/timers enabled
    case live     = 2   // gate open; publications visible
    case ending   = 3   // 10-step teardown executing
    case ended    = 4   // ledger empty, state destroyed
    case stuck    = 5   // drain timed out; state & power pinned (never freed)
}

public enum EndCause: UInt8 {
    case asked    = 0   // explicit unbind / detach
    case gone     = 1   // bus reported device absent
    case failed   = 2   // driver reported fatal hardware error
    case parent   = 3   // parent bus lease ending
    case shutdown = 4   // orderly system shutdown
}

public enum GrantKind: UInt8 {
    case none  = 0
    case regs  = 1
    case irq   = 2
    case timer = 3
    case work  = 4
    case dma   = 5
    case child = 6
    case pub   = 7
}
```

### Hot-path Gate (`Gate`) & `linear nonescaping struct GateGuard`

- `closing: Atomic[UInt32]` (`0 = open`, `1 = closing`).
- Per-CPU cache-line-aligned counters `entered[MAX_CPUS]` and `left[MAX_CPUS]` (`Atomic[UInt64]`).
- **Enter:** `entered[cpu].fetchAdd(1, order: .seqCst)` → `closing.load(order: .seqCst)`. If closing, immediately increment `left[cpu]` and throw `Errno.ENXIO`. Otherwise return a `linear nonescaping struct GateGuard` that MUST be consumed via `sink func exit()` (enforced at compile time — no leaked gate count on any `try` or early-return path).
- **Close + Drain:** `closing.store(1, order: .seqCst)`, then loop reading `sum(left)` **strictly before** `sum(entered)` (both `.seqCst`) until `sumLeft == sumEntered` or deadline expires (`LeaseState.stuck`).

### Rank-2 Generative Branding (`[Brand]`)

Multi-instance drivers (multiple `virtio-blk` / NVMe / GPU controllers) can scope queues and rings with a zero-cost phantom brand:

```vestra
public struct BrandedLease[Brand] { public let id: UInt32 }
public struct BrandedQueue[Brand] { public let index: UInt16 }

public func withBrandedLease[R](
    _ leaseId: UInt32,
    _ body: sink nonescaping linear [Brand](BrandedLease[Brand]) -> R
) -> R
```

Submitting `BrandedQueue[BrandA]` to `BrandedLease[BrandB]` is a Vestra compile error (`SPEC.md` §7.4).

## Ten-Step Ending Sequence

| Step | Action |
|---|---|
| 1 | End all child leases first (depth-first); close gate; wake lease-scoped sleepers with `ENXIO` |
| 2 | Invoke driver `stop(leaseId, cause)` under bounded deadline |
| 3 | Revoke user mappings (if any device VM objects were mapped) |
| 4 | Mask IRQ lines, drain active IRQ handlers, cancel/drain timers and work items |
| 5 | Isolate hardware via bus hook (`busIsolate`: clear PCI Bus Master Enable / Memory Space, disable INTx, detach IOMMU) |
| 6 | Settle DMA ledger entries (unmap isolated frames to `FRAME_FREE`, quarantine non-isolated frames to `FRAME_QUARANTINED`) |
| 7 | Fail remaining in-flight service requests (`failInflight`) with `ENXIO` — strictly **after** Step 6 |
| 8 | Drain `Gate` until `sum(left) == sum(entered)` (or enter `LeaseState.stuck` without freeing state) |
| 9 | Unmap MMIO regions, destroy driver state (`destroy`), release power hold |
| 10 | Close ledger: assert `activeGrants == 0`; diagnose any leaked grant by kind/name |

## Lock-Rank Ordering & Failure Handling

- `RANK_LEASE = 12` (above `RANK_KSPACE = 10`, below `RANK_GEOM = 13` and `RANK_VFS = 14`).
- Never hold a spinlock while invoking `stop`, draining IRQs, or draining `Gate`.
- Fixed-capacity ledger (`LEASE_MAX_GRANTS = 64` per lease), so teardown never allocates and never fails for OOM. If `make`/`start` fails, `leaseEnd(id, .failed)` runs automatically to revoke all partial grants cleanly.

## Verification

- `check/` model (`lease-gate-ending`) over real `lease_core` logic:
  - Clean: concurrent `enter`/`leave` racing with `close`/`drain` never frees state while an entrant is inside and always completes once entrants exit.
  - Planted bugs: (1) reading `entered` before `left` during drain; (2) failing in-flight requests before DMA isolation/settle (Step 7 before Step 6).
- `tests/host_m3` unit tests for full 10-step ordering, child cascade, stuck timeout, and `[Brand]` isolation.
- In-kernel 4-CPU forced unbind under active `virtio-blk` I/O verifying `leaseLedgerCount == 0` and clean `ENXIO` completion on all 3 ISAs.

## Non-Goals

- Single-grant revocation outside lease teardown (all non-DMA grants live for the lease's lifetime).
- Dynamic power island sleep transitions (deferred to M7).
