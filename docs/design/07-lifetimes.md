# 07 Leases and lifetimes

**Purpose.** Define who may reach a device, isolate runtime-discovered devices with Vestra's generative branding (`[Brand]`), and execute one unified ten-step teardown sequence for every ending: orderly detach, hot-unplug, hung hardware, parent power loss, or system shutdown.

## The problem

A live device has many concurrent entry paths: kernel MMIO mappings, user `mmap` mappings, interrupts, timers, queued work items, active DMA transfers, open `/dev` descriptors, mounted filesystems, and network interfaces. FreeBSD requires each driver's `detach` routine to invoke `destroy_dev`, `callout_drain`, `taskqueue_drain`, `bus_teardown_intr`, and `if_detach` in the right order by hand. GEOM is FreeBSD's best model, unifying disk teardown via *orphan* and *wither*. VestraBSD generalizes that pattern to every device and revocable kernel resource.

## The lease & generative branding (`[Brand]`)

Each driver instance owns one `Lease`. Every handle capable of reaching the device is created *from* the lease and entered into the lease's ledger:

```vestra
module core.lease

extension Lease {
    public func grantRegs(_ desc: RegDesc) throws(Errno) -> RegGrant
    public func grantIrq(_ idx: UInt32, _ ops: dyn IrqHandler) throws(Errno) -> IrqGrant
    public func grantTimer(_ fn: fn(TimerCtx) -> Unit) throws(Errno) -> TimerGrant
    public func grantWork(_ fn: fn(WorkCtx) -> Unit) throws(Errno) -> WorkGrant
    public func publishDev(_ spec: DevNodeSpec) throws(Errno) -> NodeGrant
}
```

For multi-instance runtime-discovered devices (multiple NVMe controllers, multiple GPUs, multiple xHCI hosts), VestraBSD supports rank-2 generative branding (`SPEC.md` §7.4, closing Sky1 hazard E17 at zero runtime cost):

```vestra
public func withBrandedLease(
    _ lease: Lease,
    _ body: sink nonescaping linear [Brand](BrandedLease[Brand]) -> Unit
)
// Inside `body`, queues and descriptor rings carry `Queue[Brand]`;
// submitting Device A's `Queue[BrandA]` to Device B (`BrandedLease[BrandB]`) is a compile error.
```

Only `DmaLoan` mappings normally end earlier than the lease; every remaining grant is automatically revoked in strict dependency order when the lease ends.

## The ten-step ending

Every ending, regardless of trigger, runs these ten steps in order:

| # | Step | Effect |
|---|---|---|
| 1 | **Close** | Child leases end first. The lease gate closes: new opens, ioctls, I/O requests, and submissions fail with `Errno.nxio`; sleepers inside the driver are woken with `Errno.nxio` |
| 2 | **Notify driver (`stop`)** | Driver's `stop` callback runs with a bounded deadline to quiesce or abort hardware queues |
| 3 | **Revoke user mappings** | Userland MMIO and device-local buffer mappings are unmapped on every CPU; later accesses fault to `SIGBUS` or a dead page per service policy |
| 4 | **Stop events** | Interrupt lines are masked and active IRQ handlers drained; timers and work items are cancelled and drained |
| 5 | **Isolate hardware** | PCI bus-mastering is disabled and the lease's IOMMU domain is torn down (where present) |
| 6 | **Settle DMA memory** | Lent frames return to the allocator once isolation is proven; non-isolatable bounce buffers move to `.quarantined` |
| 7 | **Fail remaining requests** | In-flight requests complete with `Errno.nxio` — strictly *after* step 6 so callers never reuse memory while DMA could still write it |
| 8 | **Drain** | Wait until every in-flight thread and gate entrant has exited driver code |
| 9 | **Drop power & state** | Destroy driver state (`deinit` / drain linear slots), release the final `PowerHold`, and allow the island to power down |
| 10 | **Close ledger** | Assert the ledger is empty (`ledger_rem == 0`). Any leaked entry is diagnosed loudly by grant name |

Drivers implement step 2 (`stop`) only. Steps 1 and 3–10 are owned by L3 Leases and cannot be forgotten or reordered.

### Uncooperative or hung hardware

If step 2 exceeds its deadline, teardown proceeds anyway: steps 3–7 require nothing from the hung device. If a driver thread fails to exit by step 8, the lease enters `.stuck`, its island transitions to `.pinned(holder: leaseId)`, its registers and state remain alive (never freed under a running thread), and the offending holder is logged.

## The gate (`Gate`)

Hot-path entry uses per-CPU atomic counters so entering a live device touches no shared cache line and takes no lock. Vestra guarantees gate exit on every return and `try` error path through either a scoped closure or a `linear nonescaping struct GateGuard`:

```vestra
public func withGate[R, using C, throws E](
    _ gate: Gate,
    _ body: sink nonescaping linear () using C throws(E) -> R
) using C throws(Errno | E) -> R {
    let guard = try gate.enter()    // returns `linear nonescaping struct GateGuard` or throws Errno.nxio
    defer { guard.exit() }          // runs on every normal return and `try` error path
    try body()
}
```

Closing sets the closing flag, issues an inter-CPU barrier/wait, and sleeps until every CPU's count reaches zero.

## Reuse across the kernel

The same gate-and-drain primitive powers GEOM orphan/wither, network interface detachment, `/dev` revocation (`revoke(2)`), jail removal, forced unmount, and module unloading ([15](15-modules.md)). Vnodes are the sole exception because the vnode lock itself serves as the gate.

## Verification

`Gate`, the ledger, and the ten-step state machine live in zero-unsafe `packages/lib/lease` (`forbid RawMemory, Mmio, Asm, Extern`) over a `protocol LeaseWorld` interface and are exhaustively model-checked in `check/` with planted-bug mutations before the first device driver is written ([14](14-verification.md)).
