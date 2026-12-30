# 04 Power

**Purpose.** Own everything that powers hardware on or off, sets its speed, and keeps it within its thermal envelope. This is the subsystem where VestraBSD departs most freely from FreeBSD, and where Vestra's `linear` types and `nonescaping` views shine brightest.

## What it replaces

FreeBSD splits clocks (`sys/dev/clk`), regulators (`sys/dev/regulator`), resets (`sys/dev/hwreset`), CPU frequency (`cpufreq(4)`), and ACPI power states into separate frameworks. Drivers sequence them manually in attach and usually leave hardware powered until detach, with no unified idle power-down and no cross-engine thermal budgeting.

Because userland expects very little here beyond CPU frequency, thermal sensors, battery/AC, and system sleep, the internal design is clean-slate.

## Three concepts

| Concept | Question answered | Example |
|---|---|---|
| **Island** | May this block's registers be touched? | GPU domain + clocks + rails + reset sequence |
| **Performance domain** | How fast does it run? | CPU cluster or GPU OPP table |
| **Thermal group** | How much combined heat may these produce? | Mac Pro 6,1: 1 CPU + 2 GPUs sharing 1 heatsink and 1 fan |

## Islands

An island is a dependency list, an ordered power-up/down recipe (derived from the machine graph), an authority mode, and an `IslandState` guarded by the island's mutex. Drivers never see the recipe.

```vestra
module core.power

public enum PowerStep {
    case domain(peerId: PeerId, domainId: UInt32)
    case rail(regulatorId: UInt32, minUv: UInt32, maxUv: UInt32)
    case clock(clockId: UInt32, rateHz: UInt64?)
    case reset(resetId: UInt32, action: ResetAction)
    case regUpdate(reg: RegBlockId, offset: UInt32, mask: UInt32, value: UInt32)
    case settleUs(micros: UInt32)
    case acpiMethod(method: AcpiMethodId)
}
```

Shared steps (e.g. one clock feeding two islands) are reference-counted at the step level.

### Access requires power — enforced by `linear` + `nonescaping`

In VestraBSD, unpowered register access and leaked power holds are **both compile errors in the language itself** (Sky1 hazards E06 & E07):

- Acquiring power on an island returns a **`linear struct PowerHold`** with `private` fields — it cannot be forged, copied, or dropped without calling `sink func release()`.
- Minting register access from a `PowerHold` returns a **`nonescaping struct LiveRegs`** marked `@bounded(by: hold)` — the compiler proves `LiveRegs` cannot outlive `hold`, and `hold.release()` cannot be called while any `LiveRegs` derived from it is still live!

```vestra
// Scoped form: acquires power, hands LiveRegs to closure, releases power on every path
public func withPower[R, using C, throws E](
    _ lease: Lease,
    _ body: sink nonescaping linear (LiveRegs) using C throws(E) -> R
) using Sleepable, C throws(Errno | E) -> R {
    let hold = try acquirePower(lease)
    defer { hold.release() }
    try body(regs(of: hold))
}

// Explicit linear hold for asynchronous busy periods spanning an IRQ:
public linear struct PowerHold {
    private let island: IslandId
    private let lease: LeaseId

    @bounded(by: self)
    public func regs() -> LiveRegs { ... }

    public sink func release() {
        let PowerHold(island: id, lease: l) = self
        releaseIslandRef(id, l)   // starts break-even idle timer when holders reach 0
    }
}

// Usage in an L4 driver (forbid RawMemory, Mmio, Asm, Extern):
func ringDoorbell(_ lease: Lease, _ q: UInt32, _ tail: UInt32) using Sleepable throws(Errno) {
    try withPower(lease, { live =>
        live.write32(nvmeDoorbellReg(q), tail)
    })
}
```

- **Zero register access without live power:** `LiveRegs` has `private` fields and can only be constructed inside `core.power` from an active `PowerHold` or an IRQ delivery context.
- **Amortized cost:** `PowerHold` values are acquired per *busy period* (and stored in an `Optional[PowerHold]` slot inside a locked driver state cell across async I/O), not per register write.
- **Interrupt handlers:** Before an island powers down, its interrupt lines are masked and drained; a running handler receives a borrowed `LiveRegs` proving the block is powered.
- **Always-on blocks:** Their island has an empty recipe; the API is identical and the runtime cost is zero.
- **User MMIO mappings:** Unmapped on all CPUs before step 1 of power-down and refaulted on next touch ([07](07-lifetimes.md)).
- **Rollback on failure:** If step *k* fails during power-up, steps *k-1*..0 undo in reverse, the island enters `.failed(step: k, err: err)`, and all waiters receive `err`.
- **Context safety:** `acquirePower` and `withPower` require `using Sleepable`; calling them from an `@interrupt` handler, spinlock, epoch section, or fence-signalling context is a **compile error**.

## Performance domains

Each performance domain holds an operating-point (OPP) table and an active ceiling:

- **Inputs:** demand from all engines in the domain ([05](05-execution.md)), thermal group ceiling, and user limits.
- **Output:** selected OPP applied through a registered `dyn Actuator` peer (SCMI, CPPC, SBI, or kernel-driven clock/rail sequencing).
- **Feedback:** CPU cluster capacity updates immediately so the scheduler avoids placing heavy threads on thermally throttled cores.

## Thermal groups

1. Sensors are polled on an adaptive cadence that tightens near trip points (or driven by hardware thermal interrupts).
2. A deterministic controller converts temperature into a group power budget.
3. The budget splits across CPU clusters, GPUs, NPUs, and VPUs by current demand and policy weight.
4. Fans and active cooling devices are actuators of the thermal group, not independent policies.
5. Critical trip triggers emergency shutdown directly (`@nopanic @without(Alloc)`) from the thermal path without waiting on drivers.

## Firmware peers

Firmware channels (SCMI mailbox, ACPI methods, PSCI, SBI, RPMh, EC) are L4 peer drivers (`forbid RawMemory, Mmio, Asm, Extern`) implementing `protocol Actuator` / `protocol FirmwarePeer` defined by L3 Power. Every firmware response is parsed at the edge from `Span[UInt8]` via `loadAs[T]`; timeouts or malformed replies transition affected islands cleanly to `.failed`.

## System sleep and shutdown

Suspend, resume, reboot, and power-off run the same graph machinery globally: quiesce leases in reverse dependency order, power down every island, then invoke the firmware sleep/reset peer. `reboot(2)`, `shutdown(8)`, `acpiconf(8)`, and `hw.acpi.*` behave as on stock FreeBSD.

## What userland sees

- `dev.cpu.N.freq`, `freq_levels`, `cx_*`, and `powerd(8)` project CPU performance domains (user requests act as policy bounds).
- `hw.acpi.*`, `/dev/acpi` ioctls, `hw.acpi.thermal.*`, `dev.cpu.N.temperature`, battery/AC state, and `devd` events project thermal groups and peers.
- VestraBSD-specific island/budget telemetry lives under a dedicated `sysctl` subtree (`kern.vb.*` / `hw.vb.*`) so it never collides with FreeBSD names.
