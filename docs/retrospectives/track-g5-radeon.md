# Milestone Retrospective: Track G5 (Radeon RDNA2 & Southern Islands `radeon` / `amdgpu` + Dynamic Sysctl Registry)

*Published: 2027-01-02 — Feedback to the Vestra Language Team (Charter D17).*

## Toolchain Snapshot

- **Vestra commit:** `a18464b` (`main`)
- **Host OS / Arch:** Fedora Linux `x86_64` (`vestrac` built in `--release` mode)
- **Targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (plus host `x86_64-linux` for `tests/host_g5` and `check/`)
- **Kernel footprint after Track G5:** 109,278 LOC across 45 kernel+`check/` packages + 7 loadable `.ko` modules, 0 `.S` files, **91,424 zero-unsafe LOC (83.7%)**, **0 new unsafe discharges in `unsafe-audit.tsv` across all 3 ISAs** (~5,987 net new Track G5 LOC at **100.0% zero-unsafe**)

---

## 1. What Went Well

1. **Full `amdgpu` 3.64.0 RDNA2 + Southern Islands driver & `amdgpu.ko` achieved 100.0% zero-unsafe.**
   - Writing the entire Layer 2 hardware engine (`packages/lib/radeon`: IP Discovery, VFCT/AtomBIOS, 4-level & 2-level GPUVM, Near/Far VRAM allocator, PM4/SDMA5/SI-DMA encoders, IH 5.2.1, UAPI codecs, MMR allow-lists, SI PowerPlay DPM planner, and `RadeonSim`), Layer 3 dynamic lease-owned sysctl registry (`core.sysctl_reg`), Layer 4 driver (`drivers.radeon`), and Layer 7 module (`modules/amdgpu/src/impl.vst`) under `forbid RawMemory, Mmio, Asm, Extern` added **0** entries to `unsafe-audit.tsv` while raising the whole-kernel zero-unsafe ratio from **82.7%** to **83.7%**.
2. **Duplicate-symbol checking (`§12.3`) cleaned up redundant unsafe code in `modules/vb_ko_rt`.**
   - `vestrac`'s `§12.3` check flagged duplicate `memcpy`/`memmove`/`memset`/`memcmp` definitions in `modules/vb_ko_rt/src/rt.vst` that overlapped `foundation.mem`. Removing those 4 redundant copies eliminated 4 `with RawMemory` blocks across all 7 `.ko` modules with zero behavioral impact.
3. **Vestra's move and exclusivity checkers caught subtle bugs at compile time.**
   - The exclusivity checker (`§5.4`) caught a live `MutSpan` view overlapping a subsequent `.span()` read in `tests/host_g5`.
   - The move checker (`§5.7`) caught 9 unintended moves of large structs out of `gRad.withLock` closures in `drivers.radeon`, steering us directly to field-level reads and explicit `copy` only where needed.
4. **Zero compiler bugs or workarounds across ~6,000 net new LOC and 2 new `check/` concurrency models.**

---

## 2. Compiler Bugs Found

**None.** Zero compiler ICEs, zero miscompilations, and zero compiler bugs were encountered across Track G5 (3-ISA kernel builds, 7 `.ko` modules, 50,000-iteration `tests/host_g5` fuzzing, 39 `check/` models, 3-ISA `./vb radtest`, and all Track G/K regressions).

---

## 3. Language Ergonomics & Spec Feedback

### ERG-G5-01 (P2): `MutSpan[T].asSpan()` read-only projection
- **Context:** In `drivers.radeon`, `privIoctl` receives `argBuf: inout MutSpan[UInt8]`, and our byte-reader helpers (`rd32`/`rd64`) took `Span[UInt8]`. Calling `arg.span()` failed because `MutSpan` does not expose a `.span()` / `.asSpan()` read-only projection.
- **What we did:** Added parallel `mRd32`/`mRd64` helpers taking `MutSpan[UInt8]` directly (mirroring `panthor.vst`).
- **Suggestion:** Providing `MutSpan[T].asSpan() -> Span[T]` (borrowing the `MutSpan` as read-only for the call) would avoid duplicating read-only parser helpers for `Span` vs `MutSpan`.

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
| Track G5 new code zero-unsafe ratio | **~5,987 / ~5,987 LOC (100.0%)** |
| Whole-kernel zero-unsafe ratio | **91,424 / 109,278 LOC (83.7%)** across 45 packages + `check/` |
| Loadable `.ko` modules audited | **7 / 7** with 0 unsafe discharges in `impl` |
| Host fuzz iterations (`tests/host_g5`) | 50,000 (0 panics across IP Discovery, VFCT/VBIOS, GPUVM, VRAM, SI DPM, `RadeonSim`) |
| `check/` concurrency models | **39 / 39 clean, 48 / 48 planted bugs caught** (+2 new models: 38–39) |
| QEMU 3-ISA `./vb radtest` | **PASS** on `amd64`, `arm64`, `riscv64` (`amdgpu.ko`, Raphael + FirePro D700, `plimit`, resets, `ledger_rem=0`) |
| Cross-subsystem regressions | `./vb drmtest amd64`, `./vb panthtest amd64`, `./vb heterotest amd64`, `./vb modtest amd64` **PASS** |
