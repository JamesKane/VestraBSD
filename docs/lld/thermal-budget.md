# LLD: Unified Thermal Budget & Performance Domains (`thermal-budget`)

*Accepted on 2026-12-31.* Milestone M7 (Power proof). High-level designs: [04 Power](../design/04-power.md), [05 Execution](../design/05-execution.md).

**Purpose.** Define the deterministic integer-only performance-domain OPP selector, multi-sensor thermal group controller, cross-engine power budget allocator (CPU clusters, GPU, NPU, VPU sharing one heatsink), active cooling fan actuator, `@nopanic @without(Alloc)` critical emergency trip path, CPU C-state/P-state management, `/dev/acpi` device node, and live stock FreeBSD `powerd(8)` integration.

---

## 1. Vestra Types and Tagged States (`packages/lib/power`, zero-unsafe, `[build] nofp = true`)

```vestra
public const MAX_OPPS: Int = 16
public const MAX_GROUP_SENSORS: Int = 8
public const MAX_GROUP_DOMAINS: Int = 8

public enum EngineKind: UInt8 {
    case cpuPerf = 0   // Big / P-core CPU cluster
    case cpuMid = 1    // Mid CPU cluster (e.g. Sky1 A720-mid)
    case cpuEff = 2    // Efficiency / E-core cluster
    case gpu = 3       // Graphics engine (Mali-G720, Radeon, etc.)
    case npu = 4       // Neural accelerator (Zhouyi NPU)
    case vpu = 5       // Video decode/encode engine (Linlon VPU)
    case display = 6   // Display pipeline (DPU)
}

public enum ThermalState: UInt8 {
    case normal = 0    // peak < passiveMc; full sustainable budget
    case passive = 1   // passiveMc <= peak < hotMc; integer PID-throttled budget
    case hot = 2       // hotMc <= peak < criticalMc; floor budget + 100% fan
    case critical = 3  // peak >= criticalMc; latched emergency trip
}

public struct Opp {
    public var freqKhz: UInt32
    public var voltageMv: UInt32
    public var powerMw: UInt32
    public var capacity: UInt16
}
```

### `@nopanic @without(Alloc)` Critical Emergency Path

Every function invoked on the critical over-temperature emergency trip path (`thermalEmergencyClamp` in `powerlib`, `thermalEmergencyTrip` in `core.power_thermal`, and `console.earlyPuts` / `platform_hw.archHaltForever`) is statically checked with `@nopanic @without(Alloc)` (verified by `tests/probes/neg_alloc_in_thermal_emergency.vst`):

- Zero heap allocations, zero panicking bounds/overflow operations, zero waiting on drivers or userspace.
- Immediately latches `emergencyShutdown = true`, transitions `state = .critical`, clamps all domains to OPP 0, commands `fanPct = 100`, logs the trip via `@nopanic` `LogBuf`, and halts when hardware trip enforcement is enabled (`emergencyTrapOnly == false`).

---

## 2. Deterministic Integer Control & Budget Allocation Algorithm

Strict integer fixed-point arithmetic only (`[build] nofp = true`, zero FP instructions in kernel):

- Temperatures in millidegrees Celsius (`Int32`, e.g., `70000` = 70.0 °C).
- Power budgets in milliwatts (`UInt32`, e.g., `15000` = 15.0 W).
- Trip points: `passiveMc` (70,000), `hotMc` (85,000), `criticalMc` (95,000), `hysteresisMc` (2,000).

### Control Step (`thermalGroupStep`)

1. **Sensor aggregation & fault detection:**
   - Computes `peakMc = max(sensor[i].tempMc)` across valid active sensors.
   - Readings outside `[-40000, 150000]` m°C or failed reads mark `faulted = true`; any fault forces fail-safe `hot` state (`minBudgetMw` + `fanPct = 100`).
2. **Latched critical emergency check (first, before anything else):**
   - If `grp.emergencyShutdown || peak >= grp.criticalMc`, runs `@nopanic @without(Alloc)` `thermalEmergencyClamp(&grp)`: latches `emergencyShutdown = true`, sets `state = .critical`, `groupBudgetMw = minBudgetMw`, `fanPct = 100`, `pollIntervalMs = 25`, clamps every active domain to OPP 0, and returns. Concurrent demand or `powerd` frequency writes CANNOT unclamp a latched critical trip until explicit `thermalGroupResetEmergency`.
3. **Adaptive polling cadence:**
   - `normal` (`peak < passiveMc - 10000`): `500 ms`
   - Approaching (`passiveMc - 10000 <= peak < passiveMc`): `100 ms`
   - `passive` / `hot` / `critical`: `25 ms`
4. **Integer PID budget controller:**
   - `errMc = passiveMc - peakMc`, anti-windup clamped `integralMc in [-200000, +200000]`.
   - `rawMw = sustainableMw + (kp * errMc) / 1000 + (ki * integralMc) / 10000 + (kd * (prevTempMc - peakMc)) / 1000`.
   - `groupBudgetMw = clamp(rawMw, minBudgetMw, maxBudgetMw)` (forced to `minBudgetMw` in `hot`).
5. **Cross-engine weighted splitter (strict invariant `allocatedMw <= groupBudgetMw`):**
   - Off islands (`IslandState.off` / `.failed`) request `0 mW` and receive `0 mW`.
   - Active domains compute `reqMw[i] = minP + (maxP - minP) * demandPct / 100` with base floor `minP = opps[0].powerMw`.
   - If `sum(reqMw) <= groupBudgetMw`: every active domain gets full `reqMw[i]`.
   - Else if `groupBudgetMw <= sum(floorMw)`: domains clamp to OPP 0.
   - Else: excess `extra = groupBudgetMw - sum(floorMw)` is divided proportionally to `(reqMw[i] - floorMw[i]) * weight[i]`, tracking `usedExtra` so `sum(curPowerMw) <= groupBudgetMw` holds strictly on every tick.
6. **Fan curve with hysteresis:**
   - `0%` at `<= fanOnMc - hysteresisMc`, linear `15%..100%` from `fanOnMc` (50 °C) to `hotMc` (85 °C), `100%` at `>= hotMc`.
7. **Immediate scheduler feedback:**
   - Every CPU performance domain's `curCapacity` is pushed immediately to `core.exec_sched.schedSetThermalCeiling(cpuId, curCapacity)` so `schedlib` avoids placing heavy tasks onto thermally throttled cores.

---

## 3. CPU Idle States (C1/C2/C3), P-states, `/dev/acpi`, and `powerd(8)`

- **Per-CPU idle manager (`packages/core/src/power_cpu.vst`, zero-unsafe):**
  - Tracks per-CPU `cxLowest` (`1=C1`, `2=C2`, `3=C3`, default `3`), `cxEntries[3]`, `cxResidencyUs[3]`, and `lastIdleUs`.
  - Break-even selection: `C3` when `cxLowest >= 3 && prevUs >= 300`, `C2` when `cxLowest >= 2 && prevUs >= 60`, else `C1`.
  - Per-CPU tick accounting (`kern.cp_time` and `kern.cp_times`): records live `CP_USER`, `CP_NICE`, `CP_SYS`, `CP_INTR`, and `CP_IDLE` ticks per CPU on every timer tick so `powerd(8)` and `top(1)` read genuine CPU load.
- **FreeBSD sysctl & `/dev/acpi` ABI:**
  - `/dev/acpi` character device (`DEV_ACPI`, `FILE_ACPI`) supporting `ACPIIO_ACAD_GET_STATUS` (`0x4004_4101`), `ACPIIO_BATT_GET_UNITS` (`0x4004_4201`), and `ACPIIO_REQSLPSTATE` (`0x8004_5004`).
  - Standard FreeBSD sysctls: `dev.cpu.0.freq` (RW Int32 MHz), `dev.cpu.0.freq_levels` (RO `"MHz/mW ..."` descending), `dev.cpu.N.cx_supported`, `dev.cpu.N.cx_lowest` (RW), `dev.cpu.N.cx_usage`, `dev.cpu.N.temperature` (tenths of Kelvin, FreeBSD `IK` format), `hw.acpi.acline`, `hw.acpi.cpu.cx_lowest` (RW), `hw.acpi.thermal.tz0.temperature`, `kern.sched.thermal_throttled`.
  - VestraBSD telemetry & control sysctls: `hw.vb.power.*` and `debug.vb.power.*`.

---

## 4. Lock-Rank Ordering & Failure Handling

- **Lock ranks:** `sync.RANK_POWER = 38` < `sync.RANK_THERMAL = 39` < `sync.RANK_RUNQ = 80`.
- `core.power_thermal` snapshots sensor IDs and island IDs under `gThermal`, queries firmware peers and `core.power_islands.powerIslandIsOff` *outside* `gThermal`, runs `thermalGroupStep` under `gThermal`, and applies actuators (`perfSet`, `fanSet`, `schedSetThermalCeiling`) *outside* `gThermal` so no lock-order inversion is possible.
- Sensor read errors or out-of-range readings trigger conservative `hot` fail-safe (`minBudgetMw`, `fanPct = 100`).

---

## 5. Verification Plan

- **Compiler probe:** `tests/probes/neg_alloc_in_thermal_emergency.vst` proving `@nopanic @without(Alloc)` rejects allocation on the emergency trip path.
- **Host tests (`tests/host_m7`):** PID convergence, strict `allocatedMw <= groupBudgetMw` across 5 simultaneous engines, thermal override of `powerd` user frequency request, fan hysteresis, fail-safe on sensor fault, critical emergency trip latching, plus 50,000-iteration fuzzing.
- **Stateless model checker (`check/`):** Model 30 (`thermal_emergency_latch`): concurrent sensor update reaching `criticalMc` vs demand/user frequency write; planted bug relaxes `critical` ceiling on a subsequent demand update.
- **Live 3-ISA QEMU exit test (`./vb powertest`):** verifies multi-engine 8000 mW thermal load (`allocated_mw <= budget_mw`, fan >= 50%, poll == 25 ms, `kern.sched.thermal_throttled >= 1`), 97 °C critical emergency latch, C1/C2/C3 residency, `dev.cpu.0.freq` scaling, `/dev/acpi`, and unmodified stock FreeBSD `/usr/sbin/powerd`.

---

## 6. Explicit Non-Goals

- Floating-point control loops (strict integer fixed-point only under `[build] nofp = true`).
- Predictive ML workload models (deterministic integer PID + explicit demand inputs).
