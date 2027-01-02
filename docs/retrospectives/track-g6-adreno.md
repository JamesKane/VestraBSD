# Milestone Retrospective: Track G6 (Qualcomm Adreno 690 `msm` & SC8280XP MDSS v8.1 Display)

*Published: 2027-01-02 — Feedback to the Vestra Language Team (Charter D17).*

## Toolchain Snapshot

- **Vestra commit:** `a18464b` (`main`)
- **Host OS / Arch:** Fedora Linux `x86_64` (`vestrac` built in `--release` mode)
- **Targets verified:** `vestrabsd-amd64`, `vestrabsd-arm64`, `vestrabsd-riscv64` (plus host `x86_64-linux` for `tests/host_g6` and `check/`)
- **Kernel footprint after Track G6:** 111,437 LOC across 46 kernel+`check/` packages + 8 loadable `.ko` modules, 0 `.S` files, **93,583 zero-unsafe LOC (84.0%)**, **0 new unsafe discharges in `unsafe-audit.tsv` across all 3 ISAs** (~2,014 net new Track G6 LOC at **100.0% zero-unsafe**)

---

## 1. What Went Well

1. **First-boot 3-ISA pass on a complete `msm` v1.13.0 + MDSS v8.1 driver (`msm.ko`) at 100.0% zero-unsafe.**
   - Reusing the Layer 3 dynamic sysctl registry (`core.sysctl_reg`), Layer 5 DRM/syncobj/PRIME/KMS core (`svc_accel`), and Layer 7 `.ko` module harness (`modules/msm`) made bringing up the Adreno 690 + SC8280XP MDSS v8.1 driver fast, clean, and 100% zero-unsafe (`forbid RawMemory, Mmio, Asm, Extern`), lifting whole-kernel zero-unsafe coverage from **83.7%** to **84.0%**.
2. **Hardware-verified Radxa Dragon Q8B silicon quirks encoded cleanly in pure Layer 2 Vestra.**
   - All Q8B hardware-verified details from `AbyssBSD-v2` (GCC/GPUCC CX GDSC power ordering, SMMUv2 CB0/CB1 `TCR_SPLIT`/`MAIR0`/`MAIR1`, HFI v2 4-dword `0xFAFA_FAFA` padding, odd-parity PM4 `PKT4`/`PKT7`, Q8B MDSS `INTR_EN`/`INTR_STATUS` swap, DP AUX `+16 B` and DP timing `+4 B` shifts, 2-pixel widebus, `< 4 GiB` SSPP scanout guard, and `11/200` `DISP_CC` `M/N/D` ratio) live in `packages/lib/adreno` and are exercised identically by `tests/host_g6` (50k fuzz) and all 3 kernel ISAs.
3. **Zero compiler bugs or workarounds.**

---

## 2. Compiler Bugs Found

**None.** Zero compiler ICEs, zero miscompilations, and zero compiler bugs across Track G6.

---

## 3. Language Ergonomics & Spec Feedback

### ERG-G6-01 (P2): `try` operator precedence with comparison operators
- **Context:** In `drivers.adreno`, writing `do { try accel_buf.bufRead(...) == len } catch _ { false }` failed typechecking because `try` binds looser than `==` (`try (bufRead(...) == len)` instead of `(try bufRead(...)) == len`).
- **What we did:** Split into `let n = try accel_buf.bufRead(...); n == len`.
- **Observation:** The error message was clear, though tighter precedence for `try` (or a quick hint suggesting parentheses / `let`) would match Swift/Rust expectations.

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
| Track G6 new code zero-unsafe ratio | **~2,014 / ~2,014 LOC (100.0%)** |
| Whole-kernel zero-unsafe ratio | **93,583 / 111,437 LOC (84.0%)** across 46 packages + `check/` |
| Loadable `.ko` modules audited | **8 / 8** with 0 unsafe discharges in `impl` |
| Host fuzz iterations (`tests/host_g6`) | 50,000 (0 panics across GMU FW, HFI v2, PM4 parity, SMMUv2 48-bit walk, `DISP_CC`, DP TU, `AdrenoSim`) |
| `check/` concurrency models | **41 / 41 clean, 50 / 50 planted bugs caught** (+2 new models: 40–41) |
| QEMU 3-ISA `./vb adrentest` | **PASS** on `amd64`, `arm64`, `riscv64` (`msm.ko`, IFPC wake, `msm` 1.13 UAPI/`VM_BIND`/PM4/MDSS/hang recovery, `ledger_rem=0`) |
| Cross-subsystem regressions | `./vb radtest amd64`, `./vb panthtest amd64`, `./vb drmtest amd64`, `./vb modtest amd64` **PASS** |
