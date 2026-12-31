# LLD: Power Islands (`islands`)

*Accepted on 2026-12-31.* Milestone M7 (Power proof). High-level designs: [04 Power](../design/04-power.md), [07 Leases and lifetimes](../design/07-lifetimes.md).

**Purpose.** Define the pure-Vestra power-island state machine, ordered power-up/down recipes, shared-step reference counting, parent-chain dependency DAG, compiler-enforced `linear struct PowerHold` and `nonescaping struct LiveRegs`, break-even idle timers, deterministic reverse rollback on step failure, and system-wide shutdown quiescing — split cleanly between zero-unsafe Layer 2 (`packages/lib/power`) and Layer 3 (`packages/core/src/power_islands.vst`), with Layer 4 firmware peer registration (`drivers.platform_bus` SCMI v2.0 for Orange Pi 6 Plus / Sky1 and built-in `scmi-sim` peer in QEMU).

---

## 1. Vestra Types, Linear Tokens, and Capability Rows

### Pure State Machine (`packages/lib/power`, `forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`)

```vestra
public const MAX_ISLANDS: Int = 32
public const MAX_ISLAND_STEPS: Int = 8
public const MAX_SHARED_STEPS: Int = 64
public const ISLAND_NONE: UInt16 = 0xffff

public enum IslandState: UInt8 {
    case off = 0           // Unpowered; no register access permitted
    case poweringUp = 1    // Executing recipe steps 0..N-1
    case on = 2            // Powered; holdCount >= 1
    case idleWait = 3      // Powered; holdCount == 0, break-even timer armed
    case poweringDown = 4  // Quiescing & executing recipe N-1..0
    case failed = 5        // Step k failed & rolled back; holds rejected until reset
}

public enum PowerStepTag: UInt8 {
    case domain = 0        // Firmware peer power domain ID (SCMI/PSCI/ACPI)
    case rail = 1          // Regulator ID + microvolt range [minUv, maxUv]
    case clock = 2         // Clock ID + target rate Hz
    case reset = 3         // Reset line ID (deassert on up, assert on down)
    case regUpdate = 4     // Gated register offset + mask + onVal/offVal
    case settleUs = 5      // Minimum settle delay in microseconds
    case acpiMethod = 6    // Peer ACPI method token (_PS0/_PS3, _ON/_OFF)
}
```

### Compile-Time Power & Register Enforcement (`packages/core/src/power_islands.vst`)

```vestra
// Linear token: MUST be explicitly released via `powerRelease(hold)`.
// Silently dropping a `PowerHold` is a compile-time error (`[linear-dropped]`).
public linear struct PowerHold {
    public let islandId: UInt16
    private let regs: mmio.RegHandle

    @bounded(by: self)
    @nopanic public func liveRegs() -> mmio.LiveRegs {
        self.regs.live()
    }
}

public func powerHold(
    islandId: UInt16,
    regs: mmio.RegHandle
) using exec_sched.Sleepable throws(errno.Errno) -> PowerHold

public func powerRelease(_ hold: sink PowerHold)

public func withPower[R: Escapable, using C, throws E: Escapable](
    islandId: UInt16,
    regs: mmio.RegHandle,
    _ body: sink nonescaping linear (mmio.LiveRegs) using C throws(E) -> R
) using exec_sched.Sleepable, C throws(errno.Errno | E) -> R
```

- **No sleeping in IRQ/spinlock context:** `powerHold` and `withPower` require `using exec_sched.Sleepable`, so calling them from an interrupt handler or inside a non-sleepable closure fails at compile time (`[missing-capability]`).
- **No leaked holds:** `PowerHold` is `linear`, so forgetting `powerRelease(hold)` on any return or error path is rejected by `vestrac`.
- **No register access after power release:** `liveRegs()` returns `nonescaping struct LiveRegs` with `@bounded(by: self)`, preventing register handles from outliving the `PowerHold` (enforced by `tests/probes/neg_regs_after_power_release.vst`).
- **Zero-unsafe L3 island manager:** `core.power_islands` uses `foundation.sync.SpinLock[T]` and `Atomic[...]` with zero `RawMemory`, `Mmio`, `Asm`, or `Extern` discharges.

---

## 2. Package Boundaries & Interfaces

- **`packages/lib/power` (`powerlib`, Layer 2, zero-unsafe):**
  - `IslandMgr`: flat fixed-capacity table of 32 `Island` slots + 64 `sharedRefs: UInt32` + step callback hooks (`PowerStepOps`).
  - `islandMgrInit`, `islandRegister` (with static DAG cycle check), `islandFindByName`, `islandHoldSync`, `islandReleaseAt`, `islandTick`, `islandResetFailed`, `islandPowerDownAll`, `islandGetStats`.
  - Pure SCMI v2.0 reply edge validator: `scmiValidateReply`, `scmiDecodeU32`, `scmiDecodeU64`, `scmiDecodeSensorMc` (rejecting truncated, misaligned, mismatched header/token, or physically impossible `<-40°C`/`>150°C` replies).
- **`packages/core/src/power_islands.vst` (`core.power_islands`, Layer 3, zero-unsafe):**
  - `PowerPeerOps`: L4 firmware peer callback struct (`powerSet`, `clockSet`, `resetSet`, `perfSet`, `sensorRead`, `fanSet`).
  - `powerInit(_ g: graph.Graph)`: registers default 8-island Sky1/generic topology (`soc-core` always-on root, `pcie-rc`, `usb-xhci`, `eth-mac`, `gpu-mali`, `npu-zhouyi`, `vpu-linlon`, `disp-dpu` with realistic shared clock/rail keys and break-even windows) and inherits `bootOn` islands in `idleWait`.
  - `powerRegisterPeer(name: Str, ops: PowerPeerOps)`: called by L4 `drivers.platform_bus` when an SCMI v2.0 mailbox is present; defaults to `scmi-sim` in QEMU.
  - `powerStartWorker()`: spawns background `power-mgr` kernel thread driving break-even idle countdowns and the thermal budget loop.
  - `powerSystemShutdown()`: powers down all non-critical islands in reverse topological order (children before parents) during `reboot(2)` / `halt -p`.
  - Diagnostic control hooks for M7 verification (`powerPulseIsland`, `powerInjectFail`, `powerResetFailed`, `powerSummary`, `powerFormatDetail`).
- **`packages/drivers/bus/src/platform_bus.vst` (Layer 4, zero-unsafe):**
  - Validates every SCMI v2.0 mailbox reply through `powerlib.scmiValidateReply` and registers `scmi` peer ops with `core.power_islands.powerRegisterPeer` when an SCMI mailbox exists in the machine graph.

---

## 3. Ownership, Lifetimes, and Lock-Rank Ordering

- **Lock rank:** `sync.RANK_POWER = 38` (above `LEASE = 12` and L4 driver locks `35`, below `RANK_THERMAL = 39`, `ZONE = 40`, `WCHAN = 65`, `TIMERS = 70`, `RUNQ = 80`).
- **State transitions:**
  1. `on`: increment `holdCount`, return `PowerHold`.
  2. `idleWait`: cancel `idleDeadlineUs`, transition `idleWait -> on`, increment `holdCount` & `cancelCount` (zero hardware transition!).
  3. `off`: acquire parent island hold recursively, transition `off -> poweringUp`, execute steps `0..stepCount-1`.
  4. Shared steps (`sharedKey > 0`): increment `sharedRefs[sharedKey]`; only the `0 -> 1` edge invokes `stepUp`, and only the `1 -> 0` edge invokes `stepDown`.
  5. `failed`: reject holds immediately with `failedErr` until `powerResetFailed` transitions `failed -> off`.
  6. On `powerRelease`: decrement `holdCount`. When `holdCount == 0` and `!alwaysOn`, transition `on -> idleWait` with `idleDeadlineUs = nowUs + breakevenUs` (or power down immediately if `breakevenUs == 0`).
  7. Break-even tick (`islandTick`): iterates islands in reverse registration order (children before parents). Only transitions `idleWait -> poweringDown -> off` if `state == .idleWait && holdCount == 0 && nowUs >= idleDeadlineUs`, runs steps `stepCount-1..0`, then releases parent hold.

---

## 4. Failure Paths and Rollback Behaviour

- If step `k` fails with `err` during `poweringUp`:
  1. Run `stepDown` in strict reverse order `k-1 .. 0` (respecting `sharedRefs`).
  2. Release any parent island hold acquired for this power-up.
  3. Transition to `IslandState.failed`, record `failedStep = k`, `failedErr = err`, set `holdCount = 0`, increment `failCount`, and throw `err`.
- Malformed or timed-out SCMI replies are rejected at the L4 edge (`EPROTO`/`ETIMEDOUT`) and trigger the exact same reverse rollback.
- `islandResetFailed(id)` transitions `failed -> off` for explicit recovery after reset or admin intervention.

---

## 5. Verification Plan

- **Compiler probes (`tests/probes/`):** `neg_dropped_power_hold.vst` (`[linear-dropped]`), `neg_regs_after_power_release.vst`, `neg_sleep_in_irq.vst`.
- **Host tests (`tests/host_m7`):** multi-step recipes, parent/child chains, shared-step refcounting across two islands, break-even cancellation on rapid re-hold, break-even expiry to `off`, mid-recipe step-`k` reverse rollback & zero leaked shared refs, SCMI reply edge validation, plus 50,000-iteration fuzzing.
- **Stateless model checker (`check/`):**
  - Model 28 (`power_breakeven_race`): concurrent `hold` vs `release` vs break-even tick; planted bug skips re-checking `holdCount == 0` before powering down.
  - Model 29 (`power_rollback_order`): concurrent waiters during failing `poweringUp`; planted bug leaks a shared step refcount or wakes waiters before rollback completes.
- **Live 3-ISA QEMU exit test (`./vb powertest`):** verifies idle islands power off (`islands_off >= 4`), demand wake & break-even auto power-down advance transitions cleanly, injected step-2 failure rolls back cleanly (`islands_failed == 1`) and recovers (`islands_failed == 0`), and `halt -p` quiesces all non-critical islands.

---

## 6. Explicit Non-Goals

- Full ACPI S3 suspend-to-RAM resume across external UEFI firmware (deferred to M10 board bring-up).
- Runtime mutation of island recipes (recipes are immutable once built from the static machine graph).
