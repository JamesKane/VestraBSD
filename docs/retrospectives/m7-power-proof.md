# Milestone Retrospective: M7 (Power Proof & Charter D12 Performance Bar)

*Published: 2026-12-31 — Feedback to the Vestra Language Team (Charter D17).*

## Toolchain Snapshot

- **Vestra commit:** `d85b0f0` (`main`, last-use view lifetimes diagnostic + `@nopanic comptime static func` support)
- **Host OS / Arch:** Fedora Linux `x86_64` (`vestrac` built in `--release` mode)
- **Targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (plus host `x86_64-linux` for `tests/host_m7`, `check/`, and 16/16 compiler probes)
- **Kernel footprint after M7:** 86,154 LOC across 40 packages + `check/`, 0 `.S` files, **68,193 zero-unsafe LOC (79.2%)**, **2,595 new M7 core+lib LOC at 100.0% zero-unsafe (0 new unsafe discharges in `unsafe-audit.tsv` across all 3 ISAs)**

---

## 1. What Went Well

1. **`linear struct PowerHold` + `nonescaping struct LiveRegs` enforced power-island discipline at compile time.**
   - In ModernBSD (C23), preventing a driver from touching a device's MMIO registers after releasing its power hold or leaking a hold on an error path relied on runtime assertions and `MB_CLEANUP` macros.
   - In Vestra (`packages/core/src/power_islands.vst`), `PowerHold` is `linear`, so forgetting to release a hold on any branch or `throw` path fails compilation with `[linear-not-consumed]` (`tests/probes/neg_dropped_power_hold.vst`). Register windows handed out while a hold is live are `nonescaping` borrows tied to the hold, so reading registers after releasing the hold fails compilation with `[moved-while-borrowed]` (`tests/probes/neg_regs_after_power_release.vst`).
2. **`@nopanic @without(Alloc)` verified the entire critical thermal emergency path end-to-end.**
   - Marking `thermalEmergencyClamp` (`packages/lib/power/src/power.vst`) and `thermalEmergencyTrip` (`packages/core/src/power_thermal.vst`) `@nopanic @without(Alloc)` caught every transitive trap (including trapping left shifts) and every allocation-capable helper in the call graph at compile time (`tests/probes/neg_alloc_in_thermal_emergency.vst`).
   - Adding `@without(Alloc)` to `foundation.log.LogBuf` and `arch.console.{earlyPutc,earlyPuts,haltForever}` let the emergency trip log a deterministic panic/throttle notice and clamp all engines without touching any allocator.
3. **`vestrac` caught a subtle `linear` closure soundness bug in `withPower` before a single line ran.**
   - Writing `withPower` with a `linear` closure parameter while calling `try powerHold(...)` before invoking the closure was immediately rejected because a `throw` from `powerHold` would drop the `linear` closure uninvoked. Switching the closure parameter to `nonescaping` fixed the contract cleanly.
4. **Zero-unsafe Layer 2 & Layer 3 power/thermal/CPU modules (`0` new `unsafe-audit.tsv` entries).**
   - All 2,595 LOC of `packages/lib/power`, `core.power_islands`, `core.power_thermal`, and `core.power_cpu` compiled cleanly with `forbid RawMemory, Mmio, Asm, Extern` and `[build] nofp = true`, driving real C1/C2/C3 residency, `dev.cpu.*`/`hw.acpi.*` sysctls, `/dev/acpi`, and unmodified FreeBSD `powerd(8)` across all 3 ISAs.
5. **Charter D12 optimization campaign achieved 21/21 PASS with zero `unsafe-audit.tsv` drift.**
   - Every D12 optimization — per-CPU `fastGetpid` trap fast paths, cached `archMmuActiveLayout()` (eliminating `cpuid` KVM VMEXITs on every page fault), in-place COW PTE downgrade + active-CPU TLB tracking, read-only/exec demand-paged `mmap()` with 16-page prefaulting, shared-`VmSpace` `vfork(2)`, global 32-stack kernel pool, generation-guarded `wchanSleepGen`, per-PID user-return work buckets, and crash-consistent UFS2 CG/dir/dinode-sector caching — landed inside existing audited boundaries or pure zero-unsafe code with **0** new entries in `unsafe-audit.tsv`.

---

## 2. Compiler Bugs Found

**None.** Zero ICEs, zero miscompilations, and zero compiler bugs were encountered across all M7 implementation work, 16/16 probes, 50,000-iteration host fuzz, 30 `check/` models, and the full D12 optimization pass across 3 ISAs.

---

## 3. Language Ergonomics & Spec Feedback

### ERG-M7-01 (P2): No wrapping shift operator (`&<<` / `&>>`) inside `@nopanic`
- **Observation:** In `@nopanic` functions (`packages/lib/power/src/power.vst`), `1 << idx` is rejected by `[nopanic]` because `<<` traps on shift count `>= bitwidth`, even when `idx` has already been bounds-checked (`idx < 32`). Vestra provides `&+`, `&-`, `&*` for wrapping arithmetic, but no `&<<` / `&>>`.
- **What we did:** Replaced bitmask shifts inside `@nopanic` loops with `bit = bit &+ bit` (or a bounded loop).
- **Suggestion:** Either provide `&<<` / `&>>` (masking the shift count modulo bitwidth, matching Rust's `wrapping_shl` / Swift's `&<<`) or a stdlib `@nopanic` `wrappingShl` / `bitMask` helper on integer types.

### ERG-M7-02 (P2): `@without(Alloc)` transitivity requires annotating leaf formatting/logging helpers
- **Observation:** Calling `foundation.log.LogBuf` methods or `arch.console.earlyPuts` from `@nopanic @without(Alloc) thermalEmergencyTrip` required propagating `@without(Alloc)` onto `LogBuf` and the early console helpers (same transitive pattern noted in Track G for `@without(Sleepable)`).
- **What we did:** Annotated `LogBuf` and `arch.console.{earlyPutc,earlyPuts,haltForever}` with `@without(Alloc)` — clean and explicit, and permanently documents that those primitives never allocate.
- **Assessment:** Working as designed for kernel emergency paths; noted alongside `ERG-G-01` only for higher-order generic polymorphism if ever revisited post-freeze.

### ERG-M7-03 (P2): `if var` binding syntax and `case a | b:` pattern reminders
- **Observation:** Minor syntax friction when writing `if var s = dst.slice(...)` (not supported; requires `if let s = dst.slice(...) { var sub = s; ... }`) and multi-case match arms (`case .off | .poweringDown:` rather than comma-separated). Both diagnostics were clear and fast to fix.

---

## 4. Tracked Workarounds

**None (`0` active workarounds).**

---

## 5. Summary Scorecard

| Metric | Value |
|---|---|
| Compiler ICEs / bugs | 0 / 0 |
| Active compiler workarounds | 0 |
| New unsafe discharges | **0** (`unsafe-audit.tsv` locked at 156 entries across 3 ISAs) |
| M7 new power/thermal/CPU-power zero-unsafe ratio | **2,595 / 2,595 LOC (100.0%)** |
| Whole-kernel zero-unsafe ratio | **68,193 / 86,154 LOC (79.2%)** |
| Compiler probes | **16 / 16 passing** (+2 new M7 probes: `neg_dropped_power_hold`, `neg_alloc_in_thermal_emergency`) |
| Host fuzz iterations (`tests/host_m7`) | 50,000 (0 panics) |
| `check/` concurrency models | **30 / 30 clean, 39 / 39 planted bugs caught** (+3 new M7 models: 28–30) |
| QEMU 3-ISA `./vb powertest` | **PASS** on `amd64`, `arm64`, `riscv64` |
| Charter D12 `./vb bench --enforce` | **21 / 21 PASS** across `amd64`, `arm64`, `riscv64` ([`docs/benchmarks/m7-d12.md`](../benchmarks/m7-d12.md)) |
| 3-ISA UFS2 power-cut survival (`./vb disktest`) | **PASS** on `amd64`, `arm64`, `riscv64` (3× random `SIGKILL` + stock `fsck_ffs -p` & `-f -n` clean) |
