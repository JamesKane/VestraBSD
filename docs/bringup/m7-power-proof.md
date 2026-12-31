# Milestone M7 Power Proof Bring-Up & Verification Report

*Published: 2026-12-31.*

VestraBSD Milestone M7 implements zero-unsafe power island management (`linear struct PowerHold` + `nonescaping struct LiveRegs`), unified multi-engine integer PID thermal budgeting with a `@nopanic @without(Alloc)` critical emergency trip, CPU C-state/P-state management with unmodified FreeBSD `powerd(8)` and `/dev/acpi`, SCMI v2.0 peer validation, and enforces the Charter D12 performance bar across `amd64`, `arm64`, and `riscv64`.

## 1. Architecture & Zero-Unsafe Scope

- **Layer 2 pure logic ([`packages/lib/power/src/power.vst`](../../packages/lib/power/src/power.vst)):** 1,228 LOC (`forbid RawMemory, Mmio, Asm, Extern`, `[build] nofp = true`). Implements the 6-state island FSM (`OFF`/`POWERING_UP`/`ON`/`IDLE_WAIT`/`POWERING_DOWN`/`FAILED`), DAG parent-child validation, shared-step refcounting, break-even idle timers, reverse failure rollback, SCMI v2.0 reply validator/decoders, OPP selector, integer PID thermal budget allocator, and `@nopanic @without(Alloc) thermalEmergencyClamp`.
- **Layer 3 power, thermal, & CPU power ([`packages/core/src/power_islands.vst`](../../packages/core/src/power_islands.vst), [`power_thermal.vst`](../../packages/core/src/power_thermal.vst), [`power_cpu.vst`](../../packages/core/src/power_cpu.vst)):** 1,367 LOC, **100% zero-unsafe** (0 new entries in `unsafe-audit.tsv`).
  - `linear struct PowerHold` and `nonescaping struct LiveRegs` make dropped power holds (`[linear-not-consumed]`) and register access after release (`[moved-while-borrowed]`) compile-time errors (verified by `tests/probes/neg_dropped_power_hold.vst` and `neg_regs_after_power_release.vst`).
  - `thermalEmergencyTrip` is `@nopanic @without(Alloc)` end-to-end across `foundation.log.LogBuf` and `arch.console` (verified by `tests/probes/neg_alloc_in_thermal_emergency.vst`).
  - `powerSystemShutdown()` quiesces all non-core islands in reverse topological order during `reboot(2)` / `halt -p`.
- **Layer 4 SCMI v2.0 peer ([`packages/drivers/bus/src/platform_bus.vst`](../../packages/drivers/bus/src/platform_bus.vst)):** Validates all firmware mailbox replies through `powerlib.scmiValidateReply` and registers with `core.power_islands.powerRegisterPeer("scmi", ...)` on hardware with an `arm,scmi` node (such as Orange Pi 6 Plus / CIX Sky1), falling back transparently to `scmi-sim` in QEMU.
- **Layer 6 FreeBSD contract ([`packages/contract/syscall/src/sysctl.vst`](../../packages/contract/syscall/src/sysctl.vst), [`io_ops.vst`](../../packages/contract/syscall/src/io_ops.vst)):** Exposes live `kern.cp_time` / `kern.cp_times` ticks, `kern.sched.thermal_throttled`, `dev.cpu.N.{freq,freq_levels,cx_supported,cx_lowest,cx_usage,temperature}`, `hw.acpi.{acline,cpu.cx_lowest,thermal.tz0.temperature}`, `/dev/acpi` (`ACPIIO_ACAD_GET_STATUS`, `ACPIIO_BATT_GET_UNITS`, `ACPIIO_REQSLPSTATE`), and `hw.vb.power.*` / `debug.vb.power.*` telemetry.

## 2. Automated Verification (`./vb powertest`)

```sh
./vb powertest amd64 arm64 riscv64
```

Verified on all three ISAs (`amd64`, `arm64`, `riscv64`) on 2026-12-31:

| Check | `amd64` | `arm64` | `riscv64` |
| :--- | :--- | :--- | :--- |
| Idle island topology (`8` islands, `soc-core` ON, `7` idle islands OFF) | `on=1 off=7 failed=0 idle_mw=1120` | `on=1 off=7 failed=0 idle_mw=1120` | `on=1 off=7 failed=0 idle_mw=1120` |
| Demand wake (`gpu-mali` + `npu-zhouyi`) & break-even power-down | `trans0=7 -> 9 -> 11, off_after=7` | `trans0=7 -> 9 -> 11, off_after=7` | `trans0=7 -> 9 -> 11, off_after=7` |
| Injected step-2 failure rollback (`FAILED`) & clean recovery | `failed=1 -> 0` | `failed=1 -> 0` | `failed=1 -> 0` |
| Multi-engine thermal budget (`5` domains under heat load) | `state=PASSIVE alloc_mw=3300<=4150 fan=85% poll=25ms sched_throttled=4` | `state=PASSIVE alloc_mw=3300<=4150 fan=85% poll=25ms sched_throttled=4` | `state=PASSIVE alloc_mw=3300<=4150 fan=85% poll=25ms sched_throttled=4` |
| Critical emergency trip (`97 C`, `@nopanic @without(Alloc)`) | `trip=1 state=CRITICAL fan=100%` | `trip=1 state=CRITICAL fan=100%` | `trip=1 state=CRITICAL fan=100%` |
| CPU C1/C2/C3 residency + `dev.cpu.0.freq` scaling | `C1/C2/C3` live (`71.39% C3`), `set_1200=1200` | `C1/C2/C3` live, `set_1200=1200` | `C1/C2/C3` live, `set_1200=1200` |
| Unmodified stock FreeBSD `/usr/sbin/powerd -v` | `POWERD_LIVE` (`acline=1`, live `cp_time`) | `POWERD_LIVE` (`acline=1`, live `cp_time`) | `POWERD_LIVE` (`acline=1`, live `cp_time`) |
| Clean `halt -p` island quiesce | Verified | Verified | Verified |

## 3. Charter D12 Performance Bar (`./vb bench --enforce`)

Full interleaved A/B/A/B medians and architectural methodology disclosures are published in [`docs/benchmarks/m7-d12.md`](../benchmarks/m7-d12.md). All **21/21** Charter D12 checks pass across `amd64`, `arm64`, and `riscv64`:

| Benchmark | `amd64` (VB vs Stock) | `arm64` (VB vs Stock) | `riscv64` (VB vs Stock) | D12 Bar |
| :--- | :---: | :---: | :---: | :---: |
| `getpid_ns` (lower better) | **21** vs 67 | **508** vs 1278 | **315** vs 2022 | PASS (3/3) |
| `fork_exit_us` (lower better) | **74** vs 126 | **421** vs 1320 | **912** vs 3427 | PASS (3/3) |
| `pipe_mb_s` (higher better) | **10018** vs 9314 | **1044** vs 440 | **362** vs 135 | PASS (3/3) |
| `mmap_fault_ns` (lower better) | **4287** vs 7482 | **9057** vs 20240 | **14096** vs 53235 | PASS (3/3) |
| `nvme_4k_iops` (higher better) | **42540** vs 27017 | **27534** vs 4034 | **9953** vs 5425 | PASS (3/3) |
| `tcp_lo_mb_s` (higher better) | **4790** vs 742 | **366** vs 171 | **180** vs 71 | PASS (3/3) |
| `broad_ms` (lower better) | **134** vs 195 | **322** vs 627 | **816** vs 1789 | PASS (3/3) |

## 4. Physical Sky1 Hardware Notes (Orange Pi 6 Plus)

When booted on physical Orange Pi 6 Plus (CIX Sky1) via `./vb metalimg arm64`, `platform_bus` binds the FDT `arm,scmi` shared-memory mailbox automatically and registers the `"scmi"` peer with `core.power_islands`, routing all 8 island power-domain transitions (`soc-core`, `pcie-rc`, `usb-xhci`, `eth-mac`, `gpu-mali`, `npu-zhouyi`, `vpu-linlon`, `disp-dpu`), OPP changes, and thermal sensor reads through real SCMI v2.0 firmware calls.
