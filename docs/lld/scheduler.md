# LLD: CPU Classes & Energy/Fairness Scheduler Policy (`scheduler`)

*Status: Accepted (2026-12-30). Milestone: M6 (First metal).*

## 1. Purpose and Scope

Implement a 100% zero-unsafe, host-testable Layer 2 scheduler policy library (`packages/lib/sched/`, `forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`) integrated into Layer 3 `core.exec_sched`, upgrading M1's priority round-robin placement to:

1. **CPU Classes & Topology**: Group CPUs by compute capacity (`1..1024`, normalized to fastest class = 1024), efficiency class (`CpuClass.perf`, `.mid`, `.eff`), cluster ID, and ISA feature mask (populated from ACPI `PPTT` / FDT `capacity-dmips-mhz` / CPUID / MIDR).
2. **ULE-Style Interactivity Scoring**: Compute `0..100` interactivity from per-thread sleep-ticks vs run-ticks so interactive/I/O-bound tasks (shells, TTYs, packet workers) get low latency without starving compute workloads.
3. **Capacity- & Thermal-Aware Placement**:
   - Incorporate per-CPU live `thermalCeiling: UInt16` (`1..1024`, default 1024; updated by L3 Power / M7 thermal governor).
   - Effective capacity: `effCap = min(baseCapacity, thermalCeiling)`.
   - Heavy/compute tasks (`utilAvg >= 512`) target highest `effCap / (loadNr + 1)` with cache-affinity bonus for `lastCpu`.
   - Light/interactive tasks (`utilAvg < 512`) prefer least-loaded idle efficiency cores (`CpuClass.eff`) whose `effCap >= max(256, utilAvg)`, respecting `cpuset` affinity and required ISA feature masks.
4. **Work-Stealing & Misfit Migration**: Idle CPUs steal the highest-urgency migratable thread from the busiest compatible CPU (or a misfit task running on a lower-capacity core when a higher-capacity core is idle).

## 2. Vestra Types (`packages/lib/sched`)

```vestra
public enum CpuClass: UInt8 {
    case perf = 0
    case mid = 1
    case eff = 2
}

public struct SchedCpuInfo {
    public var cpuId: UInt32
    public var clusterId: UInt32
    public var cls: CpuClass
    public var baseCapacity: UInt16
    public var thermalCeiling: UInt16
    public var isaFeatures: UInt64
    public var loadNr: UInt32
    public var online: Bool
}

public struct SchedTaskInfo {
    public var basePrio: UInt8
    public var utilAvg: UInt16
    public var sleepTicks: UInt32
    public var runTicks: UInt32
    public var requiredIsa: UInt64
    public var affinityMask: UInt64
    public var lastCpu: UInt32
    public var pinned: Bool
}
```

## 3. Core Policy Functions

- `schedInteractivityScore(sleepTicks: UInt32, runTicks: UInt32) -> UInt8` (`0..100`, lower = more interactive)
- `schedEffectivePrio(basePrio: UInt8, sleepTicks: UInt32, runTicks: UInt32) -> UInt8` (bounded `-16..0` interactive boost, leaving realtime priorities `< 64` untouched)
- `schedPickCpu(cpus: Span[SchedCpuInfo], ncpus: Int, task: SchedTaskInfo) -> Int`
- `schedPickStealDonor(cpus: Span[SchedCpuInfo], ncpus: Int, thiefCpu: UInt32) -> Int`

## 4. Concurrency & Userland Projection

- Preserves M1's strict lock-rank order (`RANK_RUNQ = 80`, ascending `cpuId` order when acquiring two run queues during steal).
- Projects `kern.sched.name` (`"ULE-vb"`), `kern.sched.quantum`, `kern.sched.cpu_classes`, `kern.sched.steals`, and `kern.sched.migrations` via `sysctl`.

## 5. Verification Plan

- `tests/host_m6`: hybrid P/E placement, thermal-ceiling migration, ISA feature filtering, interactivity boost, misfit work-stealing.
- Stateless model checker `check/`: Model 21 (`sched-steal-thermal`, verifying thermal-ceiling and affinity invariants during work-stealing; planted bug caught).
- Live 4-CPU SMP stress + interleaved `./vb bench` baseline vs stock FreeBSD 16 GENERIC (and ModernBSD) across `amd64`, `arm64`, and `riscv64`.

## 6. Explicit Non-Goals

- Full closed-loop M7 thermal governor (M6 exposes `schedSetThermalCeiling(cpuId, cap)` and verifies it; M7 wires live thermal sensors into it).
